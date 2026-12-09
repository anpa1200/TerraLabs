from contextlib import asynccontextmanager
from typing import Literal

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app import config
from app.catalog import get_catalog, get_lab, validate_variables
from app.db import (
    Cleanup,
    Connection,
    Deployment,
    Event,
    Job,
    RedeployConfiguration,
    RunContext,
    Session,
    initialize,
)
from app.diagnostics import cloud_evidence, run_debug
from app.security import Redactor, authenticate, decrypt, encrypt
from app.redeploy import can_redeploy, configuration_for_redeploy, remember_configuration
from app.placement import AccountMismatch, discover_placement
from app.configuration import (
    REGION_PATTERN,
    TYPE_PATTERN,
    CapacitySelection,
    ConfigurationQuotaRequest,
    configuration_capacity,
)


@asynccontextmanager
async def lifespan(app):
    config.ensure_config()
    initialize()
    yield


app = FastAPI(title="TerraLabs", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
                for item in error.errors()
            ]
        },
    )


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; connect-src 'self' https://api.ipify.org",
        }
    )
    return response


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/api/catalog", dependencies=[Depends(authenticate)])
def catalog():
    return [{k: v for k, v in lab.items() if k != "root_path"} for lab in get_catalog()]


class ConnectionInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    access_key_id: str = Field(min_length=16, max_length=128)
    secret_access_key: str = Field(min_length=20, max_length=256)
    session_token: str = Field(default="", max_length=8192)


@app.post("/api/connections", dependencies=[Depends(authenticate)], status_code=201)
def create_connection(body: ConnectionInput):
    with Session.begin() as s:
        connection = Connection(name=body.name, credentials=encrypt(body.model_dump(exclude={"name"})))
        s.add(connection)
        s.flush()
        return {"id": connection.id, "name": connection.name, "provider": "aws"}


@app.get("/api/connections", dependencies=[Depends(authenticate)])
def connections():
    with Session() as s:
        return [
            {"id": c.id, "name": c.name, "provider": c.provider, "account": c.account}
            for c in s.scalars(select(Connection).order_by(Connection.created_at.desc()))
        ]


@app.put("/api/connections/{connection_id}", dependencies=[Depends(authenticate)])
def update_connection(connection_id: str, body: ConnectionInput):
    with Session.begin() as s:
        connection = s.get(Connection, connection_id)
        if not connection:
            raise HTTPException(404, "Connection not found")
        connection.name = body.name
        connection.credentials = encrypt(body.model_dump(exclude={"name"}))
        return {"id": connection.id, "name": connection.name}


@app.post("/api/connections/{connection_id}/test", dependencies=[Depends(authenticate)])
def test_connection(connection_id: str):
    with Session.begin() as s:
        connection = s.get(Connection, connection_id)
        if not connection:
            raise HTTPException(404, "Connection not found")
        c = decrypt(connection.credentials)
        try:
            identity = boto3.client(
                "sts",
                region_name="us-east-1",
                aws_access_key_id=c["access_key_id"],
                aws_secret_access_key=c["secret_access_key"],
                aws_session_token=c.get("session_token") or None,
            ).get_caller_identity()
        except (BotoCoreError, ClientError):
            raise HTTPException(
                400, "AWS authentication failed. Check credentials, expiration, and connectivity."
            ) from None
        if connection.account and connection.account != identity["Account"]:
            raise HTTPException(
                409, "This connection is bound to another AWS account. Create a new connection."
            )
        connection.account = identity["Account"]
        return {"account": identity["Account"], "arn": identity["Arn"]}


@app.get("/api/connections/{connection_id}/placement", dependencies=[Depends(authenticate)])
def connection_placement(
    connection_id: str,
    region: str | None = Query(
        default=None, min_length=5, max_length=40, pattern=r"^[a-z]{2}(?:-[a-z]+)+-\d+$"
    ),
    windows_instance_type: str | None = Query(default=None, pattern=TYPE_PATTERN),
    collector_instance_type: str | None = Query(default=None, pattern=TYPE_PATTERN),
    dc_instance_type: str | None = Query(default=None, pattern=TYPE_PATTERN),
):
    with Session.begin() as s:
        connection = s.scalar(select(Connection).where(Connection.id == connection_id).with_for_update())
        if not connection:
            raise HTTPException(404, "Connection not found")
        credentials = decrypt(connection.credentials)
        try:
            result = discover_placement(
                credentials,
                connection.account,
                region,
                windows_instance_type,
                collector_instance_type,
                **({"dc_instance_type": dc_instance_type} if dc_instance_type else {}),
            )
        except AccountMismatch as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except (BotoCoreError, ClientError) as error:
            details = Redactor(list(credentials.values()))(str(error))
            request_id = (
                error.response.get("ResponseMetadata", {}).get("RequestId")
                if isinstance(error, ClientError)
                else None
            )
            raise HTTPException(
                502,
                f"AWS placement lookup failed: {details}"
                + (f" Request ID: {request_id}." if request_id else "")
                + " Check credentials, connectivity and ec2:DescribeRegions / ec2:DescribeAvailabilityZones / ec2:DescribeInstanceTypes / ec2:DescribeInstanceTypeOfferings permissions, then retry.",
            ) from None
        connection.account = result["account"]
        return result


def configured_quotas(connection_id, selection, request=None):
    # Serialize requests on this connection and preserve its account binding.
    with Session.begin() as s:
        connection = s.scalar(select(Connection).where(Connection.id == connection_id).with_for_update())
        if not connection:
            raise HTTPException(404, "Connection not found")
        credentials = decrypt(connection.credentials)
        try:
            report = configuration_capacity(credentials, connection.account, selection, request)
        except AccountMismatch as error:
            raise HTTPException(409, str(error)) from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except (BotoCoreError, ClientError) as error:
            detail = Redactor(list(credentials.values()))(str(error))
            request_id = (
                error.response.get("ResponseMetadata", {}).get("RequestId")
                if isinstance(error, ClientError)
                else None
            )
            raise HTTPException(
                502,
                f"AWS quota operation failed: {detail}"
                + (f" Request ID: {request_id}." if request_id else "")
                + " Refresh quotas to check the current limit and request history before retrying.",
            ) from None
        connection.account = report["account"]
        return report


@app.get("/api/connections/{connection_id}/quotas", dependencies=[Depends(authenticate)])
def configuration_quotas(
    connection_id: str,
    aws_region: str = Query(pattern=REGION_PATTERN, max_length=40),
    windows_instance_type: str = Query(pattern=TYPE_PATTERN),
    collector_instance_type: str = Query(pattern=TYPE_PATTERN),
    lab_id: Literal["windows-standalone-aws", "windows-domain-aws"] = "windows-standalone-aws",
    dc_instance_type: str | None = Query(default=None, pattern=TYPE_PATTERN),
):
    if (lab_id == "windows-domain-aws") != bool(dc_instance_type):
        raise HTTPException(422, "Specify a DC instance type only for the Active Directory lab")
    selection = CapacitySelection(
        lab_id=lab_id,
        aws_region=aws_region,
        windows_instance_type=windows_instance_type,
        collector_instance_type=collector_instance_type,
        dc_instance_type=dc_instance_type,
    )
    return configured_quotas(connection_id, selection)


@app.post("/api/connections/{connection_id}/quota-requests", dependencies=[Depends(authenticate)])
def configuration_quota_request(connection_id: str, body: ConfigurationQuotaRequest):
    return configured_quotas(connection_id, body, body)


class DeploymentInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    lab_id: str
    connection_id: str
    variables: dict = Field(default_factory=dict)
    source_deployment_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    revision: str | None = None


@app.post("/api/deployments", dependencies=[Depends(authenticate)], status_code=201)
def create_deployment(body: DeploymentInput):
    try:
        lab = get_lab(body.lab_id)
        values = validate_variables(lab, body.variables)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    with Session.begin() as s:
        if body.revision is not None and body.revision != lab["revision"]:
            raise HTTPException(
                409, "The catalog changed. Reload the configuration form and review it again."
            )
        if body.source_deployment_id:
            source = redeploy_source(s, body.source_deployment_id)
            if source.lab_id != body.lab_id:
                raise HTTPException(422, "Redeployment must use the original lab configuration.")
        if not s.get(Connection, body.connection_id):
            raise HTTPException(422, "Select a cloud connection")
        d = Deployment(
            name=body.name,
            lab_id=body.lab_id,
            connection_id=body.connection_id,
            variables=encrypt(values),
            revision=lab["revision"],
        )
        s.add(d)
        s.flush()
        remember_configuration(s, d, lab=lab, source_id=body.source_deployment_id)
        return {"id": d.id}


def redeploy_source(session, deployment_id):
    source = session.get(Deployment, deployment_id)
    if not source:
        raise HTTPException(404, "Deployment not found")
    if not can_redeploy(source, session.get(Cleanup, source.id)):
        raise HTTPException(409, "Finish destruction and verify cleanup before redeploying this lab.")
    if session.scalar(
        select(Job.id).where(Job.deployment_id == source.id, Job.status.in_(["queued", "running"]))
    ):
        raise HTTPException(409, "Wait for the original lab's active operation to finish before redeploying.")
    return source


@app.get("/api/deployments/{deployment_id}/redeploy-configuration", dependencies=[Depends(authenticate)])
def redeploy_configuration(deployment_id: str):
    with Session() as s:
        source = redeploy_source(s, deployment_id)
        try:
            lab = get_lab(source.lab_id)
        except ValueError:
            raise HTTPException(409, "This lab configuration is no longer in the catalog.") from None
        return configuration_for_redeploy(s, source, s.get(Cleanup, source.id), lab)


def serialize_deployment(d):
    return {
        "id": d.id,
        "name": d.name,
        "lab_id": d.lab_id,
        "connection_id": d.connection_id,
        "revision": d.revision,
        "status": d.status,
        "outputs": d.outputs,
        "readiness": d.readiness,
        "plan": d.plan,
        "created_at": d.created_at.isoformat(),
    }


@app.get("/api/deployments", dependencies=[Depends(authenticate)])
def deployments():
    with Session() as s:
        return [
            serialize_deployment(d)
            for d in s.scalars(select(Deployment).order_by(Deployment.created_at.desc()))
        ]


@app.get("/api/deployments/{deployment_id}", dependencies=[Depends(authenticate)])
def deployment(deployment_id: str):
    with Session() as s:
        d = s.get(Deployment, deployment_id)
        if not d:
            raise HTTPException(404, "Deployment not found")
        result = serialize_deployment(d)
        cleanup = s.get(Cleanup, d.id)
        reusable = s.get(RedeployConfiguration, d.id)
        result["redeploy"] = {
            "available": can_redeploy(d, cleanup),
            "configuration_saved": reusable is not None,
            "source_deployment_id": reusable.source_deployment_id if reusable else None,
        }
        result["cloud_activity_recorded"] = cloud_evidence(s, d, cleanup)
        if d.lab_id in {"windows-standalone-aws", "windows-domain-aws"}:
            result["windows_profile"] = (
                decrypt(d.variables).get("windows_profile")
                or (cleanup.inventory.get("windows_profile") if cleanup else None)
                or "windows11-byol"
            )
            # Old snapshots keep their supplied-host ownership, including after input purge.
            external_host = bool(decrypt(d.variables).get("dedicated_host_id")) or bool(
                cleanup and any(r["kind"] == "Dedicated Host" for r in cleanup.inventory.get("retained", []))
            )
            result["dedicated_host_ownership"] = (
                "none" if d.lab_id == "windows-domain-aws" else "external" if external_host else "deployment"
            )
        result["cleanup"] = (
            {
                "report": cleanup.report,
                "purged": cleanup.purged,
                "purge_started": cleanup.inventory.get("purge_started", False),
                "has_inventory": bool(cleanup.inventory),
                "retained": cleanup.inventory.get("retained", []),
                "inventory_count": len(cleanup.inventory.get("resources", [])),
                "capture_checks": cleanup.inventory.get("pre_destroy_checks", []),
            }
            if cleanup
            else None
        )
        result["jobs"] = [
            {"id": j.id, "operation": j.operation, "status": j.status, "created_at": j.created_at.isoformat()}
            for j in s.scalars(select(Job).where(Job.deployment_id == d.id).order_by(Job.created_at.desc()))
        ]
        contexts = list(
            s.scalars(
                select(RunContext)
                .where(RunContext.deployment_id == d.id)
                .order_by(RunContext.updated_at.desc())
            )
        )
        result["workflow"] = {
            "phase": contexts[0].phase if contexts else None,
            "prerequisites": next(
                (c.report["prerequisites"] for c in contexts if "prerequisites" in c.report), None
            ),
            "resources": next((c.report["resources"] for c in contexts if "resources" in c.report), None),
            "quota_result": next(
                (c.report["quota_result"] for c in contexts if "quota_result" in c.report), None
            ),
        }
        return result


class Operation(BaseModel):
    operation: str
    plan_digest: str | None = None
    quota_key: Literal["dedicated_hosts", "collector_vcpus"] | None = None
    desired_value: int | None = Field(default=None, strict=True, ge=1, le=100000)


@app.post("/api/deployments/{deployment_id}/jobs", dependencies=[Depends(authenticate)], status_code=202)
def enqueue(deployment_id: str, body: Operation):
    allowed = {
        "plan",
        "apply",
        "destroy-plan",
        "destroy",
        "verify",
        "verify-cleanup",
        "discard",
        "check-prerequisites",
        "request-quota",
    }
    if body.operation not in allowed:
        raise HTTPException(422, "Unsupported operation")
    try:
        with Session.begin() as s:
            d = s.get(Deployment, deployment_id)
            if not d:
                raise HTTPException(404, "Deployment not found")
            if body.operation in {"check-prerequisites", "request-quota"} and d.lab_id not in {
                "windows-standalone-aws",
                "windows-domain-aws",
            }:
                raise HTTPException(422, "This configuration has no AWS readiness adapter")
            if body.operation == "request-quota" and (body.quota_key is None or body.desired_value is None):
                raise HTTPException(422, "Choose the quota and the desired new total limit")
            cleanup = s.get(Cleanup, d.id)
            if body.operation == "discard" and cloud_evidence(s, d, cleanup):
                raise HTTPException(
                    409,
                    "An apply or cloud resource was recorded. Use the Terraform destruction workflow; local discard is blocked.",
                )
            if body.operation == "verify-cleanup" and not cloud_evidence(s, d, cleanup):
                raise HTTPException(
                    409,
                    "No apply or cloud resources were recorded. Cloud cleanup verification is not applicable; use Discard undeployed lab.",
                )
            if (
                cleanup
                and (cleanup.purged or cleanup.inventory.get("purge_started"))
                and body.operation not in {"verify-cleanup", "discard"}
            ):
                raise HTTPException(
                    409,
                    "This lab's local artifacts were purged. Create a new deployment to build another lab.",
                )
            if body.operation == "verify-cleanup" and not (cleanup and cleanup.inventory):
                raise HTTPException(
                    409, "Generate a destruction plan first to capture the resource inventory"
                )
            if body.operation in {"apply", "destroy"}:
                expected = "planned" if body.operation == "apply" else "destroy_planned"
                if d.status != expected or not d.plan.get("digest") or body.plan_digest != d.plan["digest"]:
                    raise HTTPException(409, "Generate and review a fresh plan before applying it")
                if body.operation == "destroy" and d.plan.get("operation") != "destroy-plan":
                    raise HTTPException(409, "Destruction requires a saved destroy plan")
            if body.operation == "verify" and not d.outputs:
                raise HTTPException(409, "No deployed resources to verify yet")
            job = Job(deployment_id=d.id, operation=body.operation)
            s.add(job)
            s.flush()  # unique partial index rejects concurrent plan/apply/destroy
            if body.operation == "request-quota":
                s.add(
                    RunContext(
                        job_id=job.id,
                        deployment_id=d.id,
                        request={"quota_key": body.quota_key, "desired_value": body.desired_value},
                    )
                )
            return {"id": job.id, "status": "queued"}
    except IntegrityError:
        raise HTTPException(409, "This deployment already has an active operation") from None


@app.get("/api/jobs/{job_id}/debug", dependencies=[Depends(authenticate)])
def debug_job(job_id: str):
    with Session() as s:
        job = s.get(Job, job_id)
        if not job:
            raise HTTPException(404, "Job not found")
        return run_debug(s, job, s.get(Deployment, job.deployment_id))


@app.get("/api/jobs/{job_id}/events", dependencies=[Depends(authenticate)])
def events(job_id: str, after: int = 0):
    with Session() as s:
        if not s.get(Job, job_id):
            raise HTTPException(404, "Job not found")
        return [
            {"id": e.id, "level": e.level, "message": e.message, "time": e.created_at.isoformat()}
            for e in s.scalars(
                select(Event).where(Event.job_id == job_id, Event.id > after).order_by(Event.id).limit(1000)
            )
        ]


class Recovery(BaseModel):
    runner_stopped: bool


@app.post("/api/jobs/{job_id}/recover", dependencies=[Depends(authenticate)])
def recover(job_id: str, body: Recovery):
    """Explicit crash recovery; never assume a stale heartbeat means Terraform stopped."""
    if not body.runner_stopped:
        raise HTTPException(409, "Stop the worker and verify its Terraform process exited before recovery")
    with Session.begin() as s:
        job = s.get(Job, job_id)
        if not job or job.status != "running":
            raise HTTPException(409, "Only an interrupted running job can be recovered")
        job.status = "interrupted"
        s.execute(
            update(Deployment).where(Deployment.id == job.deployment_id).values(status="interrupted", plan={})
        )
        return {
            "status": "interrupted",
            "next": "Inspect state and create a new plan; partial resources may exist.",
        }


app.mount("/static", StaticFiles(directory=config.ROOT / "app/static"), name="static")


@app.get("/")
def index():
    return FileResponse(config.ROOT / "app/static/index.html")
