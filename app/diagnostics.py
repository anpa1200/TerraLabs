"""Read-only run diagnostics. Never include state, plans, input secrets or environment."""

from sqlalchemy import select

from app.db import Cleanup, Connection, Event, Job, RunContext
from app.security import Redactor, decrypt
from app.catalog import get_lab
from app.run_flow import serialize as serialize_flow
from app.run_flow import legacy_message


def cloud_evidence(session, deployment, cleanup=None):
    attempted = False
    for job in session.scalars(
        select(Job).where(Job.deployment_id == deployment.id, Job.operation.in_(["apply", "destroy"]))
    ):
        context = session.get(RunContext, job.id)
        if (
            job.operation == "apply"
            and job.status == "failed"
            and context
            and not context.cloud_apply_started
        ):
            continue
        attempted = True
        break
    inventory = cleanup.inventory if cleanup else {}
    return bool(
        attempted
        or deployment.outputs
        or inventory.get("resources")
        or inventory.get("captured")
        or inventory.get("namespace")
        or inventory.get("unsupported")
        or inventory.get("terraform_destroy_succeeded")
    )


def run_debug(session, job, deployment):
    variables = decrypt(deployment.variables)
    connection = session.get(Connection, deployment.connection_id)
    credentials = decrypt(connection.credentials) if connection else {}
    try:
        sensitive = {v["name"] for v in get_lab(deployment.lab_id)["variables"] if v["sensitive"]}
        sensitive.update(
            k for k in variables if any(word in k.lower() for word in ("password", "secret", "token"))
        )
    except ValueError:
        sensitive = set(variables)
    redact = Redactor([*credentials.values(), *[variables[k] for k in sensitive if k in variables]])
    events = [
        {"id": e.id, "level": e.level, "message": redact(e.message), "time": e.created_at.isoformat()}
        for e in session.scalars(select(Event).where(Event.job_id == job.id).order_by(Event.id))
    ]
    errors = [e for e in events if e["level"] == "error"]
    for event in events:
        display = legacy_message(event["message"])
        if display:
            event["display_message"] = display
    context = session.get(RunContext, job.id)
    run_cleanup = (context.report or {}).get("cleanup", {}) if context else {}
    findings = [
        row
        for row in [
            *run_cleanup.get("checks", []),
            *run_cleanup.get("scans", []),
            *run_cleanup.get("inventory_capture", []),
        ]
        if row.get("status") in {"remaining", "unknown"}
    ]
    cleanup_summary = None
    if job.status == "failed" and findings:
        row = findings[0]
        cleanup_summary = redact(
            f"Cleanup is not verified: {row.get('kind') or row.get('check')} {row.get('id', '')}. {row.get('detail', '')}"
        )
    cleanup = session.get(Cleanup, deployment.id)
    evidence = cloud_evidence(session, deployment, cleanup)
    hint = "Review the error details, correct the cause and retry the appropriate operation."
    if job.operation in {"destroy-plan", "destroy", "verify-cleanup"} and not evidence:
        hint = "No apply was requested through TerraLabs and no cloud resources were recorded. Cloud cleanup verification is not applicable. Use Discard undeployed lab to remove local inputs and work files; the worker checks for state before removal."
    elif any("16" in e["message"] and "password" in e["message"].lower() for e in errors):
        hint = "The Windows password must contain 16–120 characters, uppercase, lowercase, a number and a symbol. Create a new deployment with a compliant password; retrying this run reuses its saved inputs."
    elif any("state is missing" in e["message"].lower() for e in errors):
        hint = "An apply or cloud resource was recorded, but Terraform state is missing. Restore this deployment's state or reconcile the resources before cleanup. Missing state is not evidence that resources were deleted."
    elif any(
        "releasehosts" in e["message"].lower() or "releasing ec2 host" in e["message"].lower() for e in errors
    ):
        hint = "AWS could not release the Dedicated Host. Keep this deployment's Terraform state. Resolve the reported cause (for example, ec2:ReleaseHosts permissions or remaining instances/reservation restrictions), generate a new Destroy lab plan and apply it. Verify cleanup only checks AWS; it does not retry release. A host that remains allocated can continue billing."
    elif any("being validated" in e["message"].lower() for e in errors):
        hint = "AWS is validating this account's access in the selected region. Follow the AWS email/support instructions in the error (allow up to four hours when specified). Separately check the applied Dedicated Host quota. After both are resolved, generate a fresh plan for this same deployment. Check the recorded partial resources; use Destroy lab if abandoning it."
    elif any("HostLimitExceeded" in e["message"] for e in errors):
        hint = "Refresh AWS readiness and check the exact Dedicated Host family quota, used hosts and requested total in this region. Submit an increase if needed and wait until the applied quota changes, then generate a fresh plan. Recently released hosts may take time to stop counting."
    elif any(
        "InsufficientHostCapacity" in e["message"] or "InsufficientInstanceCapacity" in e["message"]
        for e in errors
    ):
        hint = "AWS does not have placement capacity for the selected type/zone. A quota increase alone does not reserve physical capacity. Retry later with a fresh plan, or configure a different supported zone/type in a new deployment after handling existing partial resources."
    elif any("AWS readiness blocked" in e["message"] for e in errors):
        hint = "Resolve blocked or unknown readiness checks below. For quotas, request a sufficient total and refresh after AWS applies it. No Terraform apply was started by this blocked run; retain state if earlier runs created resources."
    elif any("AccessDenied" in e["message"] or "UnauthorizedOperation" in e["message"] for e in errors):
        hint = "Check the AWS action, resource and request ID in the error. Correct this connection's permissions before retrying; access denial does not establish that a resource is absent."
    elif cleanup_summary:
        hint = "Review this run's cleanup findings in the diagnostic report. Keep recovery state. Use a fresh Destroy lab plan for remaining owned resources; fix read permissions or connectivity before running Verify cleanup again."
    return {
        "schema_version": 2,
        "flow": serialize_flow(job, context, errors),
        "job": {
            "id": job.id,
            "operation": job.operation,
            "status": job.status,
            "created_at": job.created_at.isoformat(),
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "duration_seconds": (job.finished_at - job.created_at).total_seconds()
            if job.finished_at
            else None,
            "heartbeat": job.heartbeat.isoformat() if job.heartbeat else None,
        },
        "deployment": {
            "id": deployment.id,
            "lab_id": deployment.lab_id,
            "revision": deployment.revision,
            "settings": {
                k: variables.get(k)
                for k in (
                    "aws_region",
                    "availability_zone",
                    "windows_profile",
                    "windows_instance_type",
                    "collector_instance_type",
                    "dc_instance_type",
                    "domain_name",
                    "domain_netbios_name",
                )
            },
        },
        "summary": errors[0]["message"] if errors else cleanup_summary,
        "next_step": hint,
        "cloud_activity_recorded": evidence,
        "errors": errors,
        "workflow": context.report if context else None,
        "event_count": len(events),
        "events": events,
        "redaction": "Credentials and sensitive stored input values are redacted. Raw Terraform state, plans, environment and diagnostic expression values are excluded. Earlier runs contain only details recorded by that worker version.",
    }
