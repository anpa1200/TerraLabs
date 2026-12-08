import datetime as dt
import json
import os
import sys
from types import SimpleNamespace

import pytest

from app import run_flow, worker
from app.db import Cleanup, Deployment, Job, RunContext, Session, now
from app.security import Redactor


def debug(client, job):
    return client.get(f"/api/jobs/{job}/debug").json()


def enqueue(client, deployment, operation="plan"):
    return client.post(f"/api/deployments/{deployment}/jobs", json={"operation": operation}).json()["id"]


def test_queued_and_legacy_runs_never_claim_inferred_completion(client, deployment):
    job = enqueue(client, deployment)
    flow = debug(client, job)["flow"]
    assert flow["status"] == "queued" and not flow["recorded"]
    assert all(step["status"] == "pending" for step in flow["steps"])
    with Session.begin() as s:
        s.get(Job, job).status = "succeeded"
    flow = debug(client, job)["flow"]
    assert flow["steps"] == [] and "older run" in flow["summary"]


def test_running_legacy_host_wait_is_readable_without_inventing_step_history(client, deployment):
    from app.db import Event

    job = enqueue(client, deployment)
    worker.claim()
    with Session.begin() as s:
        s.add(RunContext(job_id=job, deployment_id=deployment, phase="allocating_host", report={}))
        s.add(
            Event(
                job_id=job,
                message="module.dedicated_host.aws_ec2_host.lab: Still creating... [30m11s elapsed]",
            )
        )
    data = debug(client, job)
    assert data["flow"]["steps"] == [] and not data["flow"]["recorded"]
    assert "Current reported stage: allocating the Dedicated Host" in data["flow"]["summary"]
    assert "Still allocating Dedicated Host (30m11s elapsed)" in data["events"][0]["display_message"]
    assert "Still creating..." in data["events"][0]["message"]


def test_worker_failure_identifies_step_and_never_completes_later_steps(client, deployment, monkeypatch):
    job = enqueue(client, deployment)
    worker.claim()
    monkeypatch.setattr(
        worker,
        "aws_session",
        lambda *_: SimpleNamespace(
            client=lambda _: SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
        ),
    )
    monkeypatch.setattr(worker, "assess_readiness", lambda *a, **kw: {"ready": True})
    monkeypatch.setattr(
        worker,
        "run_command",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Provider download failed")),
    )
    worker.execute(job)
    flow = debug(client, job)["flow"]
    steps = {step["key"]: step for step in flow["steps"]}
    assert flow["status"] == "failed" and "Provider download failed" in flow["error"]
    assert steps["init"]["status"] == "failed" and steps["init"]["finished_at"]
    assert steps["readiness"]["status"] == "completed"
    assert steps["plan"]["status"] == "not_run" and "started_at" not in steps["plan"]
    assert flow["elapsed_seconds"] >= 0


def test_flow_is_per_run_and_telemetry_not_ready_is_not_a_ready_claim(client, deployment, monkeypatch):
    with Session.begin() as s:
        s.get(Deployment, deployment).outputs = {"artifact_bucket": "fixture"}
    monkeypatch.setattr(
        worker,
        "aws_session",
        lambda *_: SimpleNamespace(
            client=lambda _: SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
        ),
    )
    monkeypatch.setattr(worker, "verify_telemetry", lambda *a: {"ready": False})
    job = enqueue(client, deployment, "verify")
    worker.claim()
    worker.execute(job)
    original = debug(client, job)["flow"]
    assert original["status"] == "attention" and "not ready yet" in original["summary"]
    assert original["steps"][-1]["status"] == "attention"
    with Session.begin() as s:
        s.get(Deployment, deployment).readiness = {"ready": True}
        s.get(Deployment, deployment).status = "ready"
    later = enqueue(client, deployment, "verify")
    assert debug(client, later)["flow"]["status"] == "queued"
    assert debug(client, job)["flow"]["status"] == "attention"


def test_interrupted_step_remains_unconfirmed_and_reports_heartbeat_age(client, deployment):
    job = enqueue(client, deployment)
    worker.claim()
    run_flow.start(job)
    run_flow.begin(job, "account")
    with Session.begin() as s:
        s.get(Job, job).heartbeat = now() - dt.timedelta(minutes=3)
    assert debug(client, job)["flow"]["heartbeat_age_seconds"] >= 180
    result = client.post(f"/api/jobs/{job}/recover", json={"runner_stopped": True})
    assert result.status_code == 200
    flow = debug(client, job)["flow"]
    assert flow["status"] == "interrupted" and "unconfirmed" in flow["summary"]
    assert flow["steps"][0]["status"] == "interrupted"
    assert flow["steps"][1]["status"] == "not_run"


def test_discard_has_local_only_outcome(client, deployment, monkeypatch):
    monkeypatch.setattr(worker, "aws_session", lambda *_: pytest.fail("No AWS calls for discard"))
    job = enqueue(client, deployment, "discard")
    worker.claim()
    worker.execute(job)
    data = debug(client, job)
    assert data["flow"]["status"] == "completed"
    assert "No AWS deletion or verification" in data["flow"]["summary"]
    assert all(step["status"] == "completed" for step in data["flow"]["steps"])
    assert any(e["level"] == "progress" for e in data["events"])


def test_terminal_job_keeps_polling_until_final_step_snapshot_is_saved(client, deployment):
    job = enqueue(client, deployment)
    worker.claim()
    run_flow.start(job)
    run_flow.begin(job, "account")
    with Session.begin() as s:
        s.get(Job, job).status = "failed"
        s.get(Job, job).finished_at = now()
    assert debug(client, job)["flow"]["finalizing"]
    assert debug(client, job)["flow"]["status"] == "finishing"
    run_flow.finish(job)
    assert debug(client, job)["flow"]["status"] == "failed"
    assert not debug(client, job)["flow"].get("finalizing")


def test_cleanup_failure_uses_this_runs_findings_not_a_later_cleanup_report(client, deployment):
    with Session.begin() as s:
        j = Job(deployment_id=deployment, operation="verify-cleanup", status="failed")
        s.add(j)
        s.flush()
        job = j.id
        s.add(
            RunContext(
                job_id=job,
                deployment_id=deployment,
                report={
                    "cleanup": {
                        "checks": [
                            {
                                "kind": "aws_ec2_host",
                                "id": "h-unreleased",
                                "status": "remaining",
                                "detail": "Host still allocated",
                            }
                        ]
                    }
                },
            )
        )
        s.add(
            Cleanup(
                deployment_id=deployment,
                inventory={"captured": True},
                report={"verified": True, "checks": []},
            )
        )
    data = debug(client, job)
    assert "h-unreleased" in data["summary"] and "Host still allocated" in data["summary"]
    assert "fresh Destroy lab plan" in data["next_step"]


def test_resource_progress_has_waits_and_keeps_host_verification_boundary(tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(worker, "emit", lambda job, message, level="info": messages.append((level, message)))
    monkeypatch.setattr(worker, "workflow_update", lambda *a, **kw: None)
    resource = {"resource_type": "aws_ec2_host", "addr": "module.dedicated_host.aws_ec2_host.lab"}
    events = [
        {
            "type": kind,
            "hook": {"resource": resource, "action": "delete", "elapsed_seconds": 30},
            "outputs": {"password": "must-not-appear"},
        }
        for kind in ("apply_start", "apply_progress", "apply_complete")
    ]
    code = "\n".join("print(" + repr(json.dumps(event)) + ")" for event in events)
    worker.run_command([sys.executable, "-c", code], tmp_path, os.environ.copy(), "fixture", Redactor([code]))
    activity = [message for level, message in messages if level == "progress"]
    assert any("Still releasing Dedicated Host (30s elapsed)" in message for message in activity)
    assert any("independent AWS verification is still required" in message for message in activity)
    assert "must-not-appear" not in json.dumps(messages)


def test_multiline_validation_json_logs_diagnostic_not_private_snippets(tmp_path, monkeypatch):
    messages = []
    monkeypatch.setattr(worker, "emit", lambda job, message, level="info": messages.append((level, message)))
    binary = tmp_path / "terraform"
    document = {
        "valid": False,
        "diagnostics": [
            {
                "severity": "error",
                "summary": "Invalid configuration",
                "detail": "Invalid instance selection",
                "range": {"filename": "main.tf", "start": {"line": 8, "column": 2}},
                "snippet": {"code": "private-expression-value"},
            }
        ],
    }
    binary.write_text(
        f"#!{sys.executable}\nimport sys\nprint({json.dumps(document, indent=2)!r})\nsys.exit(1)\n"
    )
    binary.chmod(0o700)
    with pytest.raises(RuntimeError, match="exited with code 1"):
        worker.run_command(
            [str(binary), "validate", "-json"], tmp_path, os.environ.copy(), "fixture", Redactor([])
        )
    assert any(
        level == "error" and "Invalid instance selection" in message and "main.tf:8:2" in message
        for level, message in messages
    )
    assert "private-expression-value" not in json.dumps(messages)


@pytest.mark.parametrize("operation", ["apply", "plan", "destroy-plan", "request-quota"])
def test_completion_outcomes_preserve_plan_and_readiness_boundaries(client, deployment, operation):
    # Completion text must not imply telemetry, deletion or quota approval from a different action.
    with Session.begin() as s:
        job = Job(deployment_id=deployment, operation=operation, status="running")
        s.add(job)
        s.flush()
        job_id = job.id
    run_flow.start(job_id)
    with Session.begin() as s:
        s.get(Job, job_id).status = "succeeded"
    run_flow.finish(job_id)
    flow = debug(client, job_id)["flow"]
    assert {
        "apply": "use Check telemetry",
        "plan": "No resources were deployed",
        "destroy-plan": "No resources were deleted",
        "request-quota": "until the applied limit is sufficient",
    }[operation] in flow["summary"]
    assert all(step["status"] == "not_run" for step in flow["steps"])
