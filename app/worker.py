"""Persistent job worker. Terraform never runs in the web request process."""

import hashlib
import json
import os
import selectors
import shutil
import signal
import socket
import subprocess
import time
import traceback

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from botocore.config import Config as AWSConfig
from sqlalchemy import select, update

from app import config, run_flow
from app.catalog import catalog_revision, get_catalog, ignore_catalog_files
from app.db import Cleanup, Connection, Deployment, Event, Job, RunContext, Session, initialize, now
from app.security import Redactor, decrypt, encrypt
from app.cleanup import capture_inventory, discover, purge_workspace, verify_cleanup
from app.redeploy import remember_configuration
from app.diagnostics import cloud_evidence
from app.capacity import check_capacity, request_increase, state_inventory

OWNER = f"{socket.gethostname()}-{os.getpid()}"


class ReadinessBlocked(ValueError):
    pass


def workflow_update(job_id, phase=None, **report):
    with Session.begin() as s:
        job = s.get(Job, job_id)
        if not job:
            return
        context = s.get(RunContext, job_id)
        if not context:
            context = RunContext(job_id=job_id, deployment_id=job.deployment_id, report={})
            s.add(context)
        context.report = {**(context.report or {}), **report}
        if phase:
            context.phase = phase
        context.updated_at = now()


def emit(job_id, message, level="info"):
    with Session.begin() as s:
        s.add(Event(job_id=job_id, message=message, level=level))
        s.execute(update(Job).where(Job.id == job_id).values(heartbeat=now()))


def claim():
    with Session.begin() as s:
        job = s.scalar(select(Job).where(Job.status == "queued").order_by(Job.created_at).limit(1))
        if job:
            claimed = s.execute(
                update(Job)
                .where(Job.id == job.id, Job.status == "queued")
                .values(status="running", owner=OWNER, heartbeat=now())
            )
            if claimed.rowcount:
                return job.id
    return None


def run_command(args, cwd, env, job_id, redactor, capture=False, timeout=3600):
    emit(job_id, redactor("Running " + " ".join(args)))
    process = subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    output = []
    validation_json = args[1:2] == ["validate"] and "-json" in args
    captured_size = 0
    pending = {"stdout": b"", "stderr": b""}
    started = heartbeat = time.monotonic()

    def log_line(raw):
        line = raw.decode("utf-8", errors="replace")
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            emit(
                job_id,
                redactor(line.rstrip()),
                "error" if line.lstrip().lower().startswith("error:") else "info",
            )
            return
        if not isinstance(event, dict):
            emit(job_id, redactor(line.rstrip()))
            return
        if event.get("type") == "outputs":
            return
        message = event.get("@message", "")
        diagnostic = event.get("diagnostic", {})
        if diagnostic:
            message = diagnostic.get("summary", "") + ": " + diagnostic.get("detail", "")
            location = diagnostic.get("range") or {}
            if location.get("filename"):
                message += f"\nLocation: {location['filename']}:{location.get('start', {}).get('line', '?')}:{location.get('start', {}).get('column', '?')}"
            if diagnostic.get("address"):
                message += "\nResource: " + diagnostic["address"]
            # Expression values/snippet code can contain secrets; never log them.
        if event.get("type") in {"apply_start", "apply_complete"}:
            resource = event.get("hook", {}).get("resource", {})
            if resource.get("resource_type") == "aws_ec2_host":
                action = event.get("hook", {}).get("action")
                if action == "create":
                    workflow_update(
                        job_id, "allocating_host" if event["type"] == "apply_start" else "deploying_resources"
                    )
                elif action == "delete":
                    workflow_update(
                        job_id,
                        "releasing_host" if event["type"] == "apply_start" else "verifying_host_release",
                    )
                    emit(
                        job_id,
                        "Releasing the deployment-owned Dedicated Host through Terraform."
                        if event["type"] == "apply_start"
                        else "Terraform reports host deletion complete; AWS release still requires independent cleanup verification.",
                    )
            elif (
                event["type"] == "apply_start"
                and event.get("hook", {}).get("action") == "delete"
                and resource.get("addr", "").startswith("module.windows.")
                and resource.get("resource_type") == "aws_instance"
            ):
                workflow_update(job_id, "terminating_windows")
        activity = run_flow.resource_message(event)
        if activity:
            emit(job_id, redactor(activity), "progress")
        if message:
            emit(job_id, redactor(message), event.get("@level", "info"))

    try:
        while selector.get_map() or process.poll() is None:
            if time.monotonic() - started > timeout:
                raise TimeoutError("Operation timed out; inspect state before retrying")
            if time.monotonic() - heartbeat > 10:
                with Session.begin() as s:
                    s.execute(update(Job).where(Job.id == job_id).values(heartbeat=now()))
                heartbeat = time.monotonic()
            for key, _ in selector.select(timeout=1):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                stream = key.data
                if (capture or validation_json) and stream == "stdout":
                    output.append(chunk)
                    captured_size += len(chunk)
                    if captured_size > 100_000_000:
                        raise RuntimeError("Terraform JSON exceeds the supported 100 MB response size")
                    continue
                pending[stream] += chunk
                while b"\n" in pending[stream]:
                    line, pending[stream] = pending[stream].split(b"\n", 1)
                    log_line(line)
                if len(pending[stream]) > 10_000_000:
                    raise RuntimeError("Terraform event exceeds the supported 10 MB line size")
        for remaining in pending.values():
            if remaining:
                log_line(remaining)
        code = process.wait()
        if validation_json:
            # validate emits one multi-line JSON document, not JSONL events.
            # Never log its raw snippets or expression values.
            try:
                validation = json.loads(b"".join(output))
                for diagnostic in validation.get("diagnostics", []):
                    log_line(
                        json.dumps(
                            {
                                "type": "diagnostic",
                                "@level": diagnostic.get("severity", "error"),
                                "diagnostic": diagnostic,
                            }
                        ).encode()
                    )
            except (ValueError, AttributeError):
                emit(
                    job_id,
                    "Terraform validation output could not be decoded; raw output was withheld to protect sensitive values.",
                    "error",
                )
                raise RuntimeError("Unable to read Terraform validation diagnostics") from None
        emit(job_id, f"Process finished: exit code {code}; elapsed {time.monotonic() - started:.2f}s")
        if code != 0:
            # Captured output can contain secrets; never return it as a diagnostic.
            raise RuntimeError(f"{args[1]} exited with code {code}; inspect the redacted run events")
        return b"".join(output).decode("utf-8", errors="replace")
    except BaseException:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        raise
    finally:
        selector.close()
        process.stdout.close()
        process.stderr.close()


def plan_summary(plan, digest, operation):
    changes = []
    counts = {"create": 0, "update": 0, "delete": 0, "replace": 0}
    for resource in plan.get("resource_changes", []):
        actions = resource["change"]["actions"]
        if actions in (["no-op"], ["read"]):
            continue
        action = "replace" if "create" in actions and "delete" in actions else actions[0]
        counts[action] = counts.get(action, 0) + 1
        changes.append({"address": resource["address"], "action": action})
    return {
        "digest": digest,
        "operation": operation,
        "counts": counts,
        "changes": changes,
        "terraform_version": plan.get("terraform_version"),
        "generated_at": now().isoformat(),
    }


def aws_session(credentials, region):
    return boto3.Session(
        region_name=region,
        aws_access_key_id=credentials["access_key_id"],
        aws_secret_access_key=credentials["secret_access_key"],
        aws_session_token=credentials.get("session_token") or None,
    )


class CleanupSession:
    """Bounded SDK timeouts and pooled clients for read-only verification sweeps."""

    def __init__(self, session):
        self.session = session
        self.region_name = session.region_name
        self.clients = {}

    def client(self, name):
        if name not in self.clients:
            self.clients[name] = self.session.client(
                name, config=AWSConfig(connect_timeout=5, read_timeout=15, retries={"max_attempts": 2})
            )
        return self.clients[name]


def save_inventory(deployment_id, state, variables, account, session, root_relative, job_id):
    with Session() as s:
        existing = s.get(Cleanup, deployment_id)
        previous = existing.inventory if existing else None
    inventory = capture_inventory(state, variables, account, previous)
    inventory["root_relative"] = root_relative
    inventory, checks = discover(session, inventory, lambda message: emit(job_id, message, "progress"))
    inventory["pre_destroy_checks"] = checks
    with Session.begin() as s:
        record = s.get(Cleanup, deployment_id)
        if not record:
            record = Cleanup(deployment_id=deployment_id)
            s.add(record)
        record.inventory = inventory
        record.updated_at = now()
    return inventory


def finish_cleanup(deployment_id, job_id, session, inventory, state, base, attempts=3):
    run_flow.begin(job_id, "verify_cleanup")
    workflow_update(job_id, "verifying_cleanup")
    for attempt in range(attempts):
        inventory, report = verify_cleanup(
            session, inventory, state, lambda message: emit(job_id, message, "progress")
        )
        with Session.begin() as s:
            record = s.get(Cleanup, deployment_id)
            record.inventory, record.report, record.updated_at = inventory, report, now()
        if report["verified"] or any(
            row["status"] == "unknown"
            for row in report["checks"] + report["scans"] + report["inventory_capture"]
        ):
            break
        if attempt + 1 < attempts:
            emit(
                job_id, "Resources remain; waiting briefly for AWS deletion propagation before checking again"
            )
            time.sleep(5)
    if report["verified"]:
        run_flow.begin(job_id, "purge")
        inventory["purge_started"] = True
        report["local_artifacts"] = "purging"
        with Session.begin() as s:
            record = s.get(Cleanup, deployment_id)
            record.inventory, record.report = inventory, report
            remember_configuration(s, s.get(Deployment, deployment_id), snapshot=base / "catalog")
        try:
            purge_workspace(base, config.DATA)
            report.update(status="verified", local_artifacts="removed", verified_at=now().isoformat())
            with Session.begin() as s:
                d = s.get(Deployment, deployment_id)
                d.variables, d.outputs, d.readiness, d.plan = encrypt({}), {}, {}, {}
                d.status = "cleanup_verified"
                record = s.get(Cleanup, deployment_id)
                record.inventory, record.report, record.purged, record.updated_at = (
                    inventory,
                    report,
                    True,
                    now(),
                )
            emit(
                job_id,
                "Cleanup verified for the recorded lab scope, including deployment-owned hosts. Local deployment files and secret inputs removed; reusable non-sensitive settings, explicitly retained resources and the shared connection remain.",
            )
            workflow_update(job_id, "cleanup_verified", cleanup=report)
            return True
        except Exception:
            report.update(verified=False, status="incomplete", local_artifacts="purge_failed")
            with Session.begin() as s:
                s.get(Cleanup, deployment_id).report = report
            raise
    with Session.begin() as s:
        d = s.get(Deployment, deployment_id)
        d.status, d.plan = "cleanup_incomplete", {}
        if inventory.get("terraform_destroy_succeeded"):
            d.outputs, d.readiness = {}, {}
        record = s.get(Cleanup, deployment_id)
        if record.purged:
            report["local_artifacts"] = "removed"
        record.inventory, record.report = inventory, report
    emit(
        job_id,
        "Cleanup is incomplete. Review remaining resources, unknown checks and capture gaps. Local recovery data is retained until verification succeeds.",
        "warning",
    )
    workflow_update(job_id, "cleanup_incomplete", cleanup=report)
    return False


def preflight_aws(session, variables):
    ec2 = session.client("ec2")
    profile = variables.get("windows_profile", "windows11-byol")
    if profile not in {"windows11-byol", "windows-server-2025"}:
        raise ValueError("Unsupported Windows profile")
    server = profile == "windows-server-2025"
    domain = bool(variables.get("dc_instance_type"))
    if domain and not server:
        raise ValueError("The AD lab requires the official Windows Server 2025 profile")
    target = variables["windows_instance_type"]
    if variables.get("dedicated_host_id"):
        # Preserve management of deployments pinned to the older supplied-host template.
        hosts = ec2.describe_hosts(HostIds=[variables["dedicated_host_id"]])["Hosts"]
        if not hosts or hosts[0]["AvailabilityZone"] != variables["availability_zone"]:
            raise ValueError("Dedicated Host must exist in the selected availability zone")
        properties = hosts[0].get("HostProperties", {})
        if properties.get("InstanceFamily") and properties["InstanceFamily"] != target.split(".")[0]:
            raise ValueError("Windows instance family does not match the Dedicated Host")
        if properties.get("InstanceType") and properties["InstanceType"] != target:
            raise ValueError("Windows instance type does not match the Dedicated Host")
    else:
        zones = ec2.describe_availability_zones(ZoneNames=[variables["availability_zone"]])[
            "AvailabilityZones"
        ]
        if (
            not zones
            or zones[0].get("RegionName") != variables["aws_region"]
            or zones[0].get("State") != "available"
            or zones[0].get("ZoneType") != "availability-zone"
        ):
            raise ValueError("Choose an available standard availability zone in the selected region")
        types = ec2.describe_instance_types(InstanceTypes=[target])["InstanceTypes"]
        windows = types[0] if types else {}
        if (not domain and not windows.get("DedicatedHostsSupported")) or "x86_64" not in windows.get(
            "ProcessorInfo", {}
        ).get("SupportedArchitectures", []):
            raise ValueError("Windows instance type must support Dedicated Hosts and x86_64")
        if "uefi" not in windows.get("SupportedBootModes", []):
            raise ValueError("Windows instance type must support UEFI")
        if not server and windows.get("NitroTpmSupport") != "supported":
            raise ValueError("Windows 11 instance type must support NitroTPM")
        offerings = ec2.describe_instance_type_offerings(
            LocationType="availability-zone",
            Filters=[
                {"Name": "location", "Values": [variables["availability_zone"]]},
                {"Name": "instance-type", "Values": [target]},
            ],
        )["InstanceTypeOfferings"]
        if not offerings:
            raise ValueError("Windows instance type is not offered in this availability zone")
        # These read-only checks do not reserve capacity or establish remaining host quota.
    image_id = variables.get("windows_ami_id")
    if server:
        image_id = session.client("ssm").get_parameter(
            Name="/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base"
        )["Parameter"]["Value"]
    images = ec2.describe_images(ImageIds=[image_id], **({"Owners": ["amazon"]} if server else {}))["Images"]
    if not images or images[0].get("Architecture") != "x86_64" or images[0].get("State") != "available":
        raise ValueError("Windows image must be an available x86_64 AMI in this region")
    image = images[0]
    if domain:
        dc_type = ec2.describe_instance_types(InstanceTypes=[variables["dc_instance_type"]])["InstanceTypes"][
            0
        ]
        if (
            "x86_64" not in dc_type.get("ProcessorInfo", {}).get("SupportedArchitectures", [])
            or dc_type["MemoryInfo"]["SizeInMiB"] < 8192
            or "uefi" not in dc_type.get("SupportedBootModes", [])
        ):
            raise ValueError("DC needs x86_64, UEFI and at least 8 GiB RAM")
        if not ec2.describe_instance_type_offerings(
            LocationType="availability-zone",
            Filters=[
                {"Name": "location", "Values": [variables["availability_zone"]]},
                {"Name": "instance-type", "Values": [variables["dc_instance_type"]]},
            ],
        )["InstanceTypeOfferings"]:
            raise ValueError("DC instance type is not offered in this availability zone")
        if any(
            m.get("DeviceName") == image.get("RootDeviceName")
            and m.get("Ebs", {}).get("VolumeSize", 0) > variables["dc_disk_gb"]
            for m in image.get("BlockDeviceMappings", [])
        ):
            raise ValueError("DC disk size cannot be smaller than the AMI root volume")
    if server and (
        not image.get("Name", "").startswith("Windows_Server-2025-English-Full-Base-")
        or image.get("Platform") != "windows"
    ):
        raise ValueError(
            "The public parameter must resolve to the official AWS Windows Server 2025 Full Base image"
        )
    if image.get("BootMode") not in {"uefi", "uefi-preferred"}:
        raise ValueError("The selected Windows image must be configured for UEFI")
    if not server and image.get("TpmSupport") != "v2.0":
        raise ValueError("The Windows 11 image must be configured for NitroTPM v2.0")
    for mapping in image.get("BlockDeviceMappings", []):
        if (
            mapping.get("DeviceName") == image.get("RootDeviceName")
            and mapping.get("Ebs", {}).get("VolumeSize", 0) > variables["windows_disk_gb"]
        ):
            raise ValueError("Windows disk size cannot be smaller than the AMI root volume")
    collector = ec2.describe_instance_types(InstanceTypes=[variables["collector_instance_type"]])[
        "InstanceTypes"
    ][0]
    if "x86_64" not in collector.get("ProcessorInfo", {}).get("SupportedArchitectures", []):
        raise ValueError("The ELK instance type must support the collector's x86_64 image")
    if collector["MemoryInfo"]["SizeInMiB"] < 16384 or collector["VCpuInfo"]["DefaultVCpus"] < 4:
        raise ValueError("The ELK profile needs at least 4 vCPU and 16 GiB RAM")
    if not ec2.describe_instance_type_offerings(
        LocationType="availability-zone",
        Filters=[
            {"Name": "location", "Values": [variables["availability_zone"]]},
            {"Name": "instance-type", "Values": [variables["collector_instance_type"]]},
        ],
    )["InstanceTypeOfferings"]:
        raise ValueError("ELK instance type is not offered in this availability zone")


def verify_telemetry(session, outputs, job_id):
    s3 = session.client("s3")
    bucket = outputs["artifact_bucket"]
    result = {}
    hosts = outputs.get("telemetry_hosts") or {"windows": None}
    if not isinstance(hosts, dict) or not hosts or not set(hosts) <= {"windows", "dc"}:
        raise ValueError("Invalid telemetry host inventory")
    for role in (*hosts, "collector"):
        try:
            response = s3.get_object(Bucket=bucket, Key=f"status/{role}.json")
            result[role] = json.loads(response["Body"].read(100_000))
            age = (now() - response["LastModified"]).total_seconds()
            result[role]["fresh"] = age < 300
        except ClientError as e:
            if e.response["Error"]["Code"] in {"NoSuchKey", "404"}:
                result[role] = {"status": "waiting", "fresh": False}
            else:
                raise
    windows = result["windows"]
    collector = result["collector"]
    ready = (
        windows.get("status") == "ready"
        and windows.get("fresh")
        and collector.get("fresh")
        and collector.get("status") == "ready"
        and all(collector.get("channels", {}).get(c, False) for c in ("security", "sysmon", "defender"))
    )
    if outputs.get("telemetry_profile") == "domain":
        ready = ready and set(hosts) == {"dc", "windows"}
        for role, hostname in hosts.items():
            report = result[role]
            ingestion = collector.get("hosts", {}).get(role, {})
            ready = ready and (
                report.get("fresh")
                and report.get("status") == "ready"
                and report.get("host", "").casefold() == hostname.casefold()
                and report.get("lab_id") == outputs.get("lab_id")
                and report.get("domain", {}).get("ready")
                and ingestion.get("ready") is True
            )
    result["ready"] = bool(ready)
    result["checked_at"] = now().isoformat()
    failures = []
    for role in (*hosts, "collector"):
        report = result[role]
        if report.get("status") == "failed":
            detail = str(report.get("error") or report.get("stage") or "unknown startup stage")
            if report.get("exit_code") is not None:
                detail += f" (exit {report['exit_code']}, line {report.get('line', '?')})"
            failures.append(f"{role.capitalize()} startup failed: {detail}")
    emit(
        job_id,
        "All expected Windows hosts and collector telemetry verified"
        if ready
        else Redactor([])("; ".join(failures) + ". Repair startup before checking telemetry again.")
        if failures
        else "Telemetry is not ready yet. Review the readiness report, wait for initialization, then check again.",
        "error" if failures else "info",
    )
    return result


def assess_readiness(session, variables, account, root, job_id, host_first, planned_changes=None):
    workflow_update(job_id, "checking_readiness")
    emit(job_id, "Checking applied AWS service quotas, current usage, image and placement compatibility")
    inventory = state_inventory(root)
    report = check_capacity(CleanupSession(session), variables, account, inventory, planned_changes)
    report["host_first"] = host_first
    try:
        preflight_aws(CleanupSession(session), variables)
        report["compatibility"] = {
            "status": "passed",
            "detail": "Image, zone, tenancy and all instance sizing checks passed.",
        }
    except (ClientError, BotoCoreError, ValueError) as error:
        report["compatibility"] = {"status": "blocked", "detail": str(error)}
        report["ready"] = False
    if inventory["status"] == "unknown":
        report["ready"] = False
        report["state_error"] = inventory["error"]
    workflow_update(
        job_id,
        "read_checks_passed" if report["ready"] else "readiness_blocked",
        prerequisites=report,
        resources=inventory,
    )
    return report


def require_readiness(report):
    if report["ready"]:
        return
    issues = []
    for quota in report["quotas"]:
        if quota["status"] != "passed":
            issues.append(
                f"{quota['name']}: "
                + (
                    quota.get("error")
                    or f"applied limit {quota['limit']}, used {quota['used']}, additional required {quota['additional']}, required total {quota['required_total']}"
                )
            )
    if report.get("compatibility", {}).get("status") != "passed":
        issues.append(report.get("compatibility", {}).get("detail", "Compatibility check incomplete"))
    if report.get("state_error"):
        issues.append(report["state_error"])
    raise ReadinessBlocked("AWS readiness blocked. " + "; ".join(issues))


def discard_undeployed(deployment_id, job_id, base):
    """Only remove local artifacts when the app never requested a cloud apply."""
    with Session() as s:
        d = s.get(Deployment, deployment_id)
        record = s.get(Cleanup, deployment_id)
        if cloud_evidence(s, d, record):
            raise ValueError(
                "An apply or cloud resource was recorded. Local discard is blocked; use Terraform destruction."
            )
        profile = decrypt(d.variables).get("windows_profile", "windows11-byol")
    # Any state or backup is evidence requiring reconciliation, even if history is missing.
    if base.exists() and any(base.rglob("*.tfstate*")):
        raise ValueError(
            "Terraform state or a state backup exists. Local discard is blocked; inspect and restore state before cleanup."
        )
    run_flow.begin(job_id, "purge")
    with Session.begin() as s:
        remember_configuration(s, s.get(Deployment, deployment_id), snapshot=base / "catalog")
    purge_workspace(base, config.DATA)
    report = {
        "status": "not_deployed",
        "verified": False,
        "checked_at": now().isoformat(),
        "local_artifacts": "removed",
        "cloud_verification": "not_applicable",
        "evidence": "No apply/destroy was requested through TerraLabs, no cloud resources were recorded, and no Terraform state or backup was found.",
        "limitations": [
            "Local discard only. Resources created outside TerraLabs are not checked or deleted. Shared cloud credentials and redacted run history remain."
        ],
    }
    with Session.begin() as s:
        d = s.get(Deployment, deployment_id)
        d.variables, d.outputs, d.plan, d.readiness, d.status = encrypt({}), {}, {}, {}, "discarded"
        record = s.get(Cleanup, deployment_id)
        if not record:
            record = Cleanup(deployment_id=deployment_id)
            s.add(record)
        record.inventory = {"local_only": True, "windows_profile": profile}
        record.report, record.purged, record.updated_at = report, True, now()
    emit(
        job_id,
        "Undeployed lab discarded: local files and secret inputs removed; reusable non-sensitive settings retained when available. No AWS calls were made; cloud cleanup verification is not applicable.",
    )


def execute(job_id):
    with Session() as s:
        job = s.get(Job, job_id)
        d = s.get(Deployment, job.deployment_id)
        c = s.get(Connection, d.connection_id)
        variables, credentials = decrypt(d.variables), decrypt(c.credentials)
        operation = job.operation
        cleanup = s.get(Cleanup, d.id)
    base = config.DATA / "deployments" / d.id
    snapshot = base / "catalog"
    vars_file = None
    root = None
    redactor = Redactor([*credentials.values(), *variables.values()])
    success = True
    blocked = False
    try:
        run_flow.start(job_id)
        run_flow.begin(job_id, "scope" if operation in {"discard", "verify-cleanup"} else "account")
        emit(job_id, f"Starting {operation}; deployment {d.id}; job {job_id}; catalog revision {d.revision}")
        if operation in {"plan", "apply", "check-prerequisites", "request-quota"}:
            workflow_update(job_id, "checking_account")
        elif operation in {"destroy-plan", "destroy", "verify-cleanup"}:
            workflow_update(
                job_id, "planning_destruction" if operation == "destroy-plan" else "checking_cleanup_scope"
            )
        if operation == "discard":
            discard_undeployed(d.id, job_id, base)
            with Session.begin() as s:
                s.execute(update(Job).where(Job.id == job_id).values(status="succeeded", finished_at=now()))
            return
        if operation == "verify-cleanup":
            with Session() as s:
                if not cloud_evidence(s, d, cleanup):
                    raise ValueError(
                        "No apply or cloud resources were recorded. Cloud cleanup verification is not applicable; use Discard undeployed lab."
                    )
            if not cleanup or not cleanup.inventory:
                raise ValueError("No pre-destruction inventory is available")
            session = CleanupSession(aws_session(credentials, cleanup.inventory["region"]))
            if cleanup.purged or cleanup.inventory.get("purge_started"):
                state = {"values": {"root_module": {}}}
            else:
                root = base / "work" / cleanup.inventory["root_relative"]
                if (
                    not root.resolve().is_relative_to((base / "work").resolve())
                    or not (root / "terraform.tfstate").is_file()
                ):
                    raise ValueError(
                        "Terraform state is missing; cleanup cannot be verified. An apply or cloud resource was recorded. Restore state or reconcile the resources; do not assume they were deleted."
                    )
                state = json.loads(
                    run_command(
                        [config.TF_BINARY, "show", "-json"],
                        root,
                        {"PATH": os.environ.get("PATH", ""), "TF_IN_AUTOMATION": "1", "TF_INPUT": "0"},
                        job_id,
                        redactor,
                        capture=True,
                    )
                )
            success = finish_cleanup(d.id, job_id, session, cleanup.inventory, state, base)
            with Session.begin() as s:
                s.execute(
                    update(Job)
                    .where(Job.id == job_id)
                    .values(status="succeeded" if success else "failed", finished_at=now())
                )
            return
        lab = next(
            (lab for lab in get_catalog(snapshot if snapshot.exists() else None) if lab["id"] == d.lab_id),
            None,
        )
        if lab is None:
            raise ValueError(
                "Configuration unavailable; retain the original catalog to manage this deployment"
            )
        redactor = Redactor(
            [*credentials.values(), *[variables.get(v["name"]) for v in lab["variables"] if v["sensitive"]]]
        )
        session = aws_session(credentials, variables["aws_region"])
        emit(job_id, "Checking AWS account identity and connection binding")
        identity = session.client("sts").get_caller_identity()
        with Session.begin() as s:
            connection = s.get(Connection, c.id)
            if connection.account and connection.account != identity["Account"]:
                raise ValueError("AWS account differs from this connection's bound account")
            connection.account = identity["Account"]
        cleanup_session = CleanupSession(session) if operation in {"destroy", "destroy-plan"} else None
        run_flow.begin(job_id, "workspace")
        if not snapshot.exists():
            if catalog_revision() != d.revision:
                raise ValueError(
                    "Catalog changed since this deployment was configured. Create a new deployment."
                )
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copytree(
                config.CATALOG,
                snapshot,
                ignore=ignore_catalog_files,
            )
        elif catalog_revision(snapshot) != d.revision:
            # Generated files are kept outside the immutable snapshot (see workspace below).
            raise ValueError("Configuration snapshot integrity check failed")
        root = base / "work" / lab["root_relative"]
        if not root.exists():
            shutil.copytree(snapshot, base / "work")
        if operation in {"plan", "apply", "check-prerequisites", "request-quota"}:
            run_flow.begin(job_id, "readiness")
            report = assess_readiness(
                session,
                variables,
                identity["Account"],
                root,
                job_id,
                lab.get("host_first", False),
                d.plan.get("changes") if operation == "apply" else None,
            )
            if operation == "request-quota":
                run_flow.begin(job_id, "quota_request")
                with Session() as s:
                    request = s.get(RunContext, job_id).request
                result = request_increase(
                    CleanupSession(session), report, request["quota_key"], request["desired_value"]
                )
                for quota in report["quotas"]:
                    if quota["key"] == request["quota_key"]:
                        quota["requests"] = [result["request"]] + [
                            previous
                            for previous in quota.get("requests", [])
                            if previous.get("Id") != result["request"].get("Id")
                        ]
                workflow_update(job_id, "quota_request_submitted", quota_result=result, prerequisites=report)
                emit(
                    job_id,
                    f"{result['message']} Request ID: {result['request'].get('Id')}; status: {result['request'].get('Status')}; requested total: {result['request'].get('DesiredValue')}",
                )
                with Session.begin() as s:
                    s.get(Job, job_id).status = "succeeded"
                    s.get(Job, job_id).finished_at = now()
                return
            require_readiness(report)
            if operation == "check-prerequisites":
                emit(
                    job_id,
                    "Read-only AWS readiness checks passed. Instances are created only when you apply a saved plan."
                    if variables.get("dc_instance_type")
                    else "Read-only AWS readiness checks passed. Host allocation still occurs only when you apply a saved plan.",
                )
                with Session.begin() as s:
                    s.get(Job, job_id).status = "succeeded"
                    s.get(Job, job_id).finished_at = now()
                return
        inherited = {
            "PATH",
            "HOME",
            "LANG",
            "LC_ALL",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
        }
        env = {k: v for k, v in os.environ.items() if k in inherited}
        env.update(
            AWS_ACCESS_KEY_ID=credentials["access_key_id"],
            AWS_SECRET_ACCESS_KEY=credentials["secret_access_key"],
            AWS_DEFAULT_REGION=variables["aws_region"],
            AWS_MAX_ATTEMPTS="3",
            AWS_RETRY_MODE="standard",
            TF_IN_AUTOMATION="1",
            TF_INPUT="0",
        )
        if credentials.get("session_token"):
            env["AWS_SESSION_TOKEN"] = credentials["session_token"]
        # The worker is the only service that mounts this directory.
        os.umask(0o077)
        vars_file = root / "deployment.auto.tfvars.json"
        vars_file.write_text(json.dumps(variables))
        vars_file.chmod(0o600)
        plan_file = root / "deployment.tfplan"

        def run(args, **kw):
            return run_command([config.TF_BINARY, *args], root, env, job_id, redactor, **kw)

        if operation == "verify":
            run_flow.begin(job_id, "telemetry")
            readiness = verify_telemetry(session, d.outputs, job_id)
            with Session.begin() as s:
                s.execute(
                    update(Deployment)
                    .where(Deployment.id == d.id)
                    .values(readiness=readiness, status="ready" if readiness["ready"] else "configuring")
                )
        else:
            run_flow.begin(job_id, "init")
            run(["init", "-input=false", "-no-color"])
            if operation in {"plan", "destroy-plan"}:
                if operation == "plan":
                    workflow_update(job_id, "planning")
                run_flow.begin(job_id, "validate")
                run(["validate", "-json"])
                args = ["plan", "-input=false", "-json", "-lock-timeout=60s", f"-out={plan_file.name}"]
                if operation == "destroy-plan":
                    args.append("-destroy")
                run_flow.begin(job_id, "plan")
                run(args)
                plan = json.loads(run(["show", "-json", plan_file.name], capture=True))
                if operation == "destroy-plan":
                    run_flow.begin(job_id, "inventory")
                    save_inventory(
                        d.id,
                        plan.get("prior_state") or json.loads(run(["show", "-json"], capture=True)),
                        variables,
                        identity["Account"],
                        cleanup_session,
                        lab["root_relative"],
                        job_id,
                    )
                run_flow.begin(job_id, "save_plan")
                digest = hashlib.sha256(plan_file.read_bytes()).hexdigest()
                with Session.begin() as s:
                    s.execute(
                        update(Deployment)
                        .where(Deployment.id == d.id)
                        .values(
                            plan=plan_summary(plan, digest, operation),
                            status="planned" if operation == "plan" else "destroy_planned",
                        )
                    )
                if operation == "plan":
                    workflow_update(job_id, "plan_ready")
                else:
                    workflow_update(job_id, "destroy_plan_ready")
            else:
                run_flow.begin(job_id, "saved_plan")
                if not plan_file.exists() or hashlib.sha256(plan_file.read_bytes()).hexdigest() != d.plan.get(
                    "digest"
                ):
                    raise ValueError("Saved plan missing or changed; generate a new plan")
                if operation == "destroy":
                    run_flow.begin(job_id, "inventory")
                    inventory = save_inventory(
                        d.id,
                        json.loads(run(["show", "-json"], capture=True)),
                        variables,
                        identity["Account"],
                        cleanup_session,
                        lab["root_relative"],
                        job_id,
                    )
                    if any(check["status"] == "unknown" for check in inventory["pre_destroy_checks"]):
                        raise ValueError(
                            "Resource inventory is incomplete. Fix the read-permission or connectivity gaps before destruction so attached data can be verified afterward."
                        )
                    workflow_update(job_id, "destroying_resources")
                    emit(
                        job_id,
                        "Applying the saved destroy plan: terminate lab instances, release deployment-owned Dedicated Hosts, then verify AWS absence before removing local state.",
                    )
                if operation == "apply":
                    with Session.begin() as s:
                        s.get(RunContext, job_id).cloud_apply_started = True
                    workflow_update(
                        job_id, "allocating_host" if lab.get("host_first") else "deploying_resources"
                    )
                    emit(
                        job_id,
                        "Applying the saved plan. Terraform allocates the Dedicated Host before other AWS resources."
                        if lab.get("host_first")
                        else "Applying an older pinned configuration; resource creation may run concurrently with host allocation.",
                    )
                    emit(
                        job_id,
                        "AWS API retries are bounded. If a zone lacks host capacity, review the reported AWS alternatives and create a new deployment in a supported zone.",
                        "progress",
                    )
                run_flow.begin(job_id, operation)
                run(["apply", "-input=false", "-json", "-lock-timeout=60s", plan_file.name])
                if operation == "apply":
                    workflow_update(job_id, "configuring_telemetry", resources=state_inventory(root))
                if operation == "destroy":
                    workflow_update(job_id, "verifying_cleanup", resources=state_inventory(root))
                    inventory["terraform_destroy_succeeded"] = True
                    state = json.loads(run(["show", "-json"], capture=True))
                    with Session.begin() as s:
                        s.get(Cleanup, d.id).inventory = inventory
                        target = s.get(Deployment, d.id)
                        target.status, target.plan = "verifying_cleanup", {}
                    success = finish_cleanup(d.id, job_id, cleanup_session, inventory, state, base)
                    with Session.begin() as s:
                        s.execute(
                            update(Job)
                            .where(Job.id == job_id)
                            .values(status="succeeded" if success else "failed", finished_at=now())
                        )
                    return
                run_flow.begin(job_id, "outputs")
                raw_outputs = json.loads(run(["output", "-json"], capture=True))
                outputs = {k: v["value"] for k, v in raw_outputs.items() if not v.get("sensitive")}
                with Session.begin() as s:
                    s.execute(
                        update(Deployment)
                        .where(Deployment.id == d.id)
                        .values(
                            outputs=outputs,
                            plan={},
                            readiness={},
                            status="configuring",
                        )
                    )
                plan_file.unlink(missing_ok=True)
                if operation == "apply":
                    emit(
                        job_id,
                        "Infrastructure created. Windows and ELK initialize independently; use Check telemetry to verify readiness.",
                    )
        with Session.begin() as s:
            s.execute(update(Job).where(Job.id == job_id).values(status="succeeded", finished_at=now()))
    except Exception as e:
        blocked = isinstance(e, ReadinessBlocked)
        if operation in {"plan", "apply", "check-prerequisites", "request-quota"}:
            extra = {"resources": state_inventory(root)} if root else {}
            workflow_update(
                job_id, "readiness_blocked" if isinstance(e, ReadinessBlocked) else "failed", **extra
            )
        elif operation in {"destroy-plan", "destroy", "verify-cleanup"}:
            workflow_update(job_id, "cleanup_failed")
        emit(job_id, redactor(f"{type(e).__name__}: {e}"), "error")
        emit(
            job_id,
            redactor("Exception traceback (without local variable values):\n" + traceback.format_exc()),
            "debug",
        )
        if isinstance(e, ClientError):
            metadata = e.response.get("ResponseMetadata", {})
            emit(
                job_id,
                redactor(
                    f"AWS operation: {e.operation_name}; code: {e.response.get('Error', {}).get('Code')}; HTTP status: {metadata.get('HTTPStatusCode')}; request ID: {metadata.get('RequestId')}; retry attempts: {metadata.get('RetryAttempts')}"
                ),
                "debug",
            )
        with Session.begin() as s:
            s.execute(update(Job).where(Job.id == job_id).values(status="failed", finished_at=now()))
            if operation not in {"check-prerequisites", "request-quota"}:
                s.execute(
                    update(Deployment)
                    .where(Deployment.id == d.id)
                    .values(
                        status="preflight_blocked"
                        if isinstance(e, ReadinessBlocked)
                        else operation.replace("-", "_") + "_failed",
                        plan={},
                    )
                )
            if operation in {"destroy", "verify-cleanup"}:
                record = s.get(Cleanup, d.id)
                if record:
                    record.report = {
                        **(record.report or {}),
                        "verified": False,
                        "status": "incomplete",
                        "error": redactor(f"{type(e).__name__}: {e}"),
                        "checked_at": now().isoformat(),
                    }
    finally:
        if vars_file:
            vars_file.unlink(missing_ok=True)
        run_flow.finish(job_id, blocked=blocked)


def main():
    def terminate(signum, frame):
        raise KeyboardInterrupt("Worker stopping; interrupting Terraform before exiting")

    signal.signal(signal.SIGTERM, terminate)
    config.ensure_config()
    initialize()
    while True:
        job_id = claim()
        if job_id:
            execute(job_id)
        else:
            time.sleep(2)


if __name__ == "__main__":
    main()
