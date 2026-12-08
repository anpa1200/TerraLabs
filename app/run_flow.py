"""Per-run progress evidence; never infer successful steps from a later deployment."""

import copy
import datetime as dt
import re

from app.db import Deployment, Event, Job, RunContext, Session, now

STEPS = {
    "account": ("Connect to AWS", "Check credentials and confirm the saved AWS account."),
    "workspace": (
        "Prepare lab configuration",
        "Check the pinned configuration and prepare this lab's workspace.",
    ),
    "readiness": (
        "Check AWS quotas and compatibility",
        "Read applied limits, usage, image, region, zone and instance compatibility.",
    ),
    "init": ("Initialize Terraform", "Load the providers and backend needed for this configuration."),
    "validate": ("Validate configuration", "Check the Terraform configuration before planning changes."),
    "plan": (
        "Calculate resource changes",
        "Read AWS and calculate the saved plan. This step does not deploy or delete resources.",
    ),
    "save_plan": (
        "Save plan for review",
        "Save the exact plan and its resource-change summary for the next action.",
    ),
    "saved_plan": ("Check saved plan", "Verify the saved plan exists and matches the reviewed digest."),
    "inventory": (
        "Record cleanup inventory",
        "Record owned resource IDs and discover attached data before deletion.",
    ),
    "apply": (
        "Create or update lab resources",
        "Apply the saved plan. Live resource events below show host, network, Windows and ELK operations.",
    ),
    "outputs": (
        "Save connection details",
        "Save non-secret outputs. Guest setup and telemetry need a separate check.",
    ),
    "destroy": (
        "Delete lab resources and release host",
        "Apply the saved destroy plan, including any deployment-owned Dedicated Host.",
    ),
    "scope": ("Check cleanup scope", "Check recorded ownership, cloud activity and recovery state."),
    "verify_cleanup": (
        "Verify absence in AWS",
        "Check recorded IDs, ownership scans and empty Terraform state. Terraform completion alone is insufficient.",
    ),
    "purge": (
        "Remove local deployment files",
        "Remove this lab's working files and secret inputs after checks pass; retain non-sensitive settings for redeployment.",
    ),
    "telemetry": (
        "Check Windows and log delivery",
        "Read fresh endpoint and collector reports, including Security, Defender and Sysmon ingestion.",
    ),
    "quota_request": (
        "Submit quota request",
        "Submit or reuse the requested increase. AWS approval and an applied limit are separate.",
    ),
}
OPERATIONS = {
    "plan": ("Generate deployment plan", "account workspace readiness init validate plan save_plan"),
    "apply": ("Deploy saved plan", "account workspace readiness init saved_plan apply outputs"),
    "destroy-plan": ("Plan lab destruction", "account workspace init validate plan inventory save_plan"),
    "destroy": (
        "Destroy lab and verify cleanup",
        "account workspace init saved_plan inventory destroy verify_cleanup purge",
    ),
    "verify-cleanup": ("Verify cleanup", "scope verify_cleanup purge"),
    "verify": ("Check telemetry", "account workspace telemetry"),
    "discard": ("Discard undeployed lab", "scope purge"),
    "check-prerequisites": ("Check AWS readiness", "account workspace readiness"),
    "request-quota": ("Request AWS quota increase", "account workspace readiness quota_request"),
}


def template(operation):
    title, keys = OPERATIONS.get(operation, (operation, ""))
    return {
        "title": title,
        "steps": [
            {"key": key, "title": STEPS[key][0], "description": STEPS[key][1], "status": "pending"}
            for key in keys.split()
        ],
    }


def start(job_id):
    with Session.begin() as s:
        job = s.get(Job, job_id)
        context = s.get(RunContext, job_id)
        if not context:
            context = RunContext(job_id=job_id, deployment_id=job.deployment_id, report={})
            s.add(context)
        context.report = {
            **(context.report or {}),
            "flow": {
                **template(job.operation),
                "status": "running",
                "started_at": now().isoformat(),
                "recorded": True,
            },
        }
        context.updated_at = now()


def begin(job_id, key):
    """Call only after the preceding step returned successfully; no guessed completion."""
    with Session.begin() as s:
        context = s.get(RunContext, job_id)
        if not context or not context.report.get("flow"):
            return  # Legacy runs and isolated diagnostic calls have no structured flow.
        flow = copy.deepcopy(context.report["flow"])
        target = next((step for step in flow["steps"] if step["key"] == key), None)
        if target is None or target["status"] == "running":
            return
        timestamp = now()
        for step in flow["steps"]:
            if step["status"] == "running":
                step.update(status="completed", finished_at=timestamp.isoformat())
        target.update(status="running", started_at=timestamp.isoformat())
        context.report = {**context.report, "flow": flow}
        context.updated_at = timestamp
        s.add(Event(job_id=job_id, level="progress", message=f"{target['title']}: {target['description']}"))
        s.get(Job, job_id).heartbeat = timestamp


def finish(job_id, blocked=False):
    with Session.begin() as s:
        job = s.get(Job, job_id)
        context = s.get(RunContext, job_id)
        if not context or not context.report.get("flow") or job.status not in {"succeeded", "failed"}:
            return  # Interrupted workers remain in-progress until explicit recovery.
        d = s.get(Deployment, job.deployment_id)
        flow = copy.deepcopy(context.report["flow"])
        status = "blocked" if blocked else "failed" if job.status == "failed" else "completed"
        outcomes = {
            "plan": "Plan ready for review. No resources were deployed by this run.",
            "destroy-plan": "Destroy plan ready for review. No resources were deleted by this run.",
            "apply": "Infrastructure changes completed. Windows and ELK may still be initializing; use Check telemetry.",
            "destroy": "Cleanup verified for the recorded scope, including owned hosts. Local deployment files removed.",
            "verify-cleanup": "Cleanup verified for the recorded scope. Local deployment files removed.",
            "discard": "Undeployed lab discarded locally. No AWS deletion or verification was performed.",
            "check-prerequisites": "AWS readiness checks passed. No resources were allocated.",
            "request-quota": "Quota request recorded. Refresh AWS readiness until the applied limit is sufficient.",
            "verify": "Fresh endpoint and collector reports confirm Security, Defender and Sysmon log delivery.",
        }
        if job.operation == "verify" and job.status == "succeeded" and not d.readiness.get("ready"):
            status = "attention"
        summary = (
            "AWS readiness blocked this run. Resolve the quota or compatibility findings, then retry."
            if blocked
            else "Run failed. Review the recorded error and next action below; later steps were not run."
            if status == "failed"
            else "Telemetry is not ready yet. Review the readiness report, allow initialization to finish, then check again."
            if status == "attention"
            else outcomes.get(job.operation, "Run completed.")
        )
        timestamp = now()
        for step in flow["steps"]:
            if step["status"] == "running":
                step.update(status=status, finished_at=timestamp.isoformat())
            elif step["status"] == "pending":
                step["status"] = "not_run"
        flow.update(status=status, summary=summary, finished_at=timestamp.isoformat())
        context.report = {**context.report, "flow": flow}
        context.updated_at = timestamp
        s.add(Event(job_id=job_id, level="progress", message=summary))


def seconds(start, end):
    def parse(value):
        value = dt.datetime.fromisoformat(value) if isinstance(value, str) else value
        return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value

    return max(0, (parse(end) - parse(start)).total_seconds()) if start and end else None


def serialize(job, context, errors):
    flow = copy.deepcopy((context.report or {}).get("flow")) if context else None
    timestamp = now()
    if not flow:
        flow = {**template(job.operation), "recorded": False, "status": job.status}
        if job.status != "queued":
            flow["steps"] = []
            flow["summary"] = (
                "This older run has no step history. Its recorded events and diagnostics remain available below."
            )
            phases = {
                "checking_account": "connecting to AWS",
                "checking_readiness": "checking AWS quotas and compatibility",
                "planning": "calculating the Terraform plan",
                "allocating_host": "allocating the Dedicated Host",
                "deploying_resources": "creating lab resources",
                "configuring_telemetry": "initializing Windows and ELK",
                "terminating_windows": "terminating Windows",
                "releasing_host": "releasing the Dedicated Host",
                "verifying_cleanup": "verifying resource absence in AWS",
            }
            if job.status == "running" and context and context.phase in phases:
                flow["summary"] = (
                    f"Current reported stage: {phases[context.phase]}. Detailed step history is unavailable for this older run; live events continue below."
                )
    if job.status in {"succeeded", "failed"} and flow["status"] == "running":
        # The terminal job update and final step snapshot are separate commits.
        # Keep polling across this short window without claiming completion.
        flow["finalizing"] = (seconds(job.finished_at or job.heartbeat, timestamp) or 0) < 90
        if flow["finalizing"]:
            flow["status"] = "finishing"
            flow["summary"] = "Saving the final step results…"
    if (job.status == "interrupted" or flow.get("finalizing") is False) and flow["status"] == "running":
        # A recovered interrupted job has no evidence that its active step completed.
        flow["status"] = "interrupted"
        flow["summary"] = (
            "Run interrupted. The active step's outcome is unconfirmed; inspect state before retrying."
        )
        for step in flow["steps"]:
            if step["status"] == "running":
                step["status"] = "interrupted"
            elif step["status"] == "pending":
                step["status"] = "not_run"
    flow["elapsed_seconds"] = seconds(
        flow.get("started_at"), flow.get("finished_at") or job.finished_at or timestamp
    )
    flow["heartbeat_age_seconds"] = seconds(job.heartbeat, timestamp)
    flow["observed_at"] = timestamp.isoformat()
    for step in flow["steps"]:
        step["duration_seconds"] = seconds(
            step.get("started_at"), step.get("finished_at") or job.finished_at or timestamp
        )
    if errors:
        flow["error"] = errors[0]["message"]
    return flow


def resource_message(event):
    """Use only safe hook metadata; omit values, outputs and diagnostic snippets."""
    kind = event.get("type")
    if kind not in {"apply_start", "apply_progress", "apply_complete", "apply_errored"}:
        return None
    hook = event.get("hook") or {}
    resource = hook.get("resource") or {}
    address = resource.get("addr", "")
    resource_type = resource.get("resource_type", "")
    labels = {
        "aws_ec2_host": "Dedicated Host",
        "aws_vpc": "lab network",
        "aws_subnet": "subnet",
        "aws_ebs_volume": "data disk",
        "aws_s3_bucket": "artifact bucket",
        "aws_ssm_parameter": "lab credential parameter",
        "aws_instance": "virtual machine",
    }
    label = labels.get(resource_type, resource_type.replace("aws_", "").replace("_", " ") or "resource")
    if resource_type == "aws_instance":
        label = (
            "Windows endpoint"
            if address.startswith("module.windows.")
            else "ELK server"
            if address.startswith("module.collector.")
            else label
        )
    action = hook.get("action")
    verbs = {
        "create": ("Creating", "Created"),
        "update": ("Updating", "Updated"),
        "delete": ("Deleting", "Deleted"),
        "read": ("Reading", "Read"),
    }
    if action not in verbs:
        return None
    doing, done = verbs[action]
    if resource_type == "aws_ec2_host":
        doing, done = {
            "create": ("Allocating", "Allocated"),
            "delete": ("Releasing", "Released according to Terraform:"),
        }.get(action, (doing, done))
    message = f"{done if kind == 'apply_complete' else doing} {label}"
    if kind == "apply_progress":
        elapsed = hook.get("elapsed_seconds")
        message = f"Still {doing.lower()} {label}" + (
            f" ({elapsed:g}s elapsed)" if isinstance(elapsed, (int, float)) else ""
        )
    elif kind == "apply_errored":
        message = f"Failed while {doing.lower()} {label}; see the AWS/Terraform error details"
    if resource_type == "aws_ec2_host" and action == "delete" and kind == "apply_complete":
        message += "; independent AWS verification is still required"
    return message + (f" · {address}" if address else "")


def legacy_message(message):
    """Translate recognizable old wait/start events; retain raw text in the technical log."""
    match = re.fullmatch(
        r'([\w.\[\]"-]+): (Still )?(creating|destroying|modifying)\.\.\.(?: \[([0-9hms.]+) elapsed\])?',
        message,
        re.IGNORECASE,
    )
    if not match:
        return None
    address, waiting, action, elapsed = match.groups()
    resource_type = next((part for part in address.split(".") if part.startswith("aws_")), "")
    if not resource_type:
        return None
    text = resource_message(
        {
            "type": "apply_progress" if waiting else "apply_start",
            "hook": {
                "action": {"creating": "create", "destroying": "delete", "modifying": "update"}[
                    action.lower()
                ],
                "resource": {"resource_type": resource_type, "addr": address},
            },
        }
    )
    if elapsed:
        text = text.replace(" · ", f" ({elapsed} elapsed) · ", 1)
    return text
