import json
import os
import sys

import pytest
from sqlalchemy import select
from botocore.exceptions import ClientError

from app import config, worker
from app.cleanup import error_detail
from app.db import Cleanup, Deployment, Event, Job, Session
from app.security import Redactor, decrypt


@pytest.mark.parametrize(
    "password,missing",
    [
        ("Short!Ab1", "16–120"),
        ("A" * 121 + "b1!", "16–120"),
        ("lowercase-only!12345", "uppercase"),
        ("UPPERCASE-ONLY!12345", "lowercase"),
        ("No-Numbers-Here!Long", "number"),
        ("NoSymbolsHere1234567", "symbol"),
    ],
)
def test_password_rejected_before_persistence(client, connection, variables, password, missing):
    response = client.post(
        "/api/deployments",
        json={
            "name": "invalid",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "variables": {**variables, "windows_admin_password": password},
        },
    )
    assert response.status_code == 422 and missing in response.text
    assert password not in response.text
    with Session() as s:
        assert not list(s.scalars(select(Deployment))) and not list(s.scalars(select(Job)))


def test_debug_all_events_and_auth_redaction(client, deployment, variables):
    with Session.begin() as s:
        job = Job(deployment_id=deployment, operation="plan", status="failed")
        s.add(job)
        s.flush()
        job_id = job.id
        s.add_all(Event(job_id=job_id, message=f"event {i}") for i in range(1002))
        s.add(
            Event(
                job_id=job_id,
                level="error",
                message="Password must contain 16–120 characters. " + variables["windows_admin_password"],
            )
        )
        s.add(Event(job_id=job_id, level="debug", message="authorization=Bearer temporary-token-value"))
    assert client.get(f"/api/jobs/{job_id}/debug", headers={"Authorization": ""}).status_code == 401
    response = client.get(f"/api/jobs/{job_id}/debug")
    data = response.json()
    assert data["event_count"] == 1004 and len(data["events"]) == 1004
    assert "16–120" in data["summary"] and "new deployment" in data["next_step"]
    assert (
        variables["windows_admin_password"] not in response.text
        and "temporary-token-value" not in response.text
    )


def test_debug_explains_original_no_apply_cleanup_failure(client, deployment):
    with Session.begin() as s:
        j = Job(deployment_id=deployment, operation="verify-cleanup", status="failed")
        s.add(j)
        s.flush()
        job_id = j.id
        s.add(
            Event(
                job_id=job_id,
                level="error",
                message="ValueError: Terraform state is missing; cleanup cannot be verified",
            )
        )
    detail = client.get(f"/api/jobs/{job_id}/debug").json()
    assert not detail["cloud_activity_recorded"] and "Discard undeployed lab" in detail["next_step"]


def test_discard_undeployed_no_cloud_calls_and_no_verified_cloud_claim(client, deployment, monkeypatch):
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True)
    (base / "private.tfvars.json").write_text("fixture input")
    with Session.begin() as s:
        s.add(Cleanup(deployment_id=deployment, inventory={"resources": [], "captured": False}))
    verification = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "verify-cleanup"})
    assert verification.status_code == 409 and "not applicable" in verification.text
    monkeypatch.setattr(worker, "aws_session", lambda *_: pytest.fail("Discard must not call AWS"))
    monkeypatch.setattr(worker, "run_command", lambda *a, **kw: pytest.fail("Discard must not run Terraform"))
    job = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "discard"}).json()["id"]
    worker.claim()
    worker.execute(job)
    with Session() as s:
        d = s.get(Deployment, deployment)
        c = s.get(Cleanup, deployment)
        assert s.get(Job, job).status == "succeeded" and d.status == "discarded"
        assert decrypt(d.variables) == {} and c.purged
        assert not c.report["verified"] and c.report["cloud_verification"] == "not_applicable"
    assert not base.exists()
    assert client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).status_code == 409


@pytest.mark.parametrize("evidence", ["apply", "state", "backup", "inventory"])
def test_discard_refuses_cloud_evidence_and_keeps_inputs(client, deployment, monkeypatch, evidence):
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True)
    (base / "retain.txt").write_text("fixture")
    if evidence in {"state", "backup"}:
        (base / ("terraform.tfstate" + (".backup" if evidence == "backup" else ""))).write_text("{}")
    with Session.begin() as s:
        if evidence == "apply":
            s.add(Job(deployment_id=deployment, operation="apply", status="failed"))
        if evidence == "inventory":
            s.add(
                Cleanup(
                    deployment_id=deployment,
                    inventory={"resources": [{"kind": "aws_instance", "id": "i-fixture"}]},
                )
            )
    monkeypatch.setattr(worker, "aws_session", lambda *_: pytest.fail("No cloud calls"))
    response = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "discard"})
    if evidence in {"apply", "inventory"}:
        assert response.status_code == 409
    else:
        worker.claim()
        worker.execute(response.json()["id"])
        with Session() as s:
            assert s.get(Job, response.json()["id"]).status == "failed"
    with Session() as s:
        assert decrypt(s.get(Deployment, deployment).variables)
    assert (base / "retain.txt").exists()


def test_captured_stdout_does_not_hide_stderr_diagnostics(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(worker, "emit", lambda job, message, *args: events.append(message))
    script = "import sys; print('private-state-output'); print('Error: useful detail',file=sys.stderr); sys.exit(2)"
    with pytest.raises(RuntimeError, match="exited with code 2"):
        worker.run_command(
            [sys.executable, "-c", script],
            tmp_path,
            os.environ.copy(),
            "fixture",
            Redactor([script]),
            capture=True,
        )
    assert any("Error: useful detail" in e for e in events)
    assert not any("private-state-output" in e for e in events)
    assert any("exit code 2; elapsed" in e for e in events)


def test_terraform_location_preserved_without_expression_values(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(worker, "emit", lambda job, message, *args: events.append(message))
    event = {
        "type": "diagnostic",
        "@level": "error",
        "diagnostic": {
            "summary": "Invalid input",
            "detail": "Password length invalid",
            "range": {"filename": "variables.tf.json", "start": {"line": 113, "column": 21}},
            "address": "var.windows_admin_password",
            "snippet": {"code": "do-not-export", "values": [{"value": "private-value"}]},
        },
    }
    payload = json.dumps(event)
    script = "print(" + repr(payload) + ")"
    worker.run_command(
        [sys.executable, "-c", script], tmp_path, os.environ.copy(), "fixture", Redactor([script])
    )
    assert any("variables.tf.json:113:21" in e and "var.windows_admin_password" in e for e in events)
    assert not any("private-value" in e or "do-not-export" in e for e in events)


def test_redactor_preserves_password_instructions_and_masks_assignments():
    message = 'Use a password containing uppercase. password="hidden" authorization: Bearer abc123'
    result = Redactor()(message)
    assert "password containing uppercase" in result and "hidden" not in result and "abc123" not in result


def test_destroy_progress_waits_for_independent_host_verification(tmp_path, monkeypatch):
    phases, messages = [], []
    monkeypatch.setattr(worker, "workflow_update", lambda job, phase, **kw: phases.append(phase))
    monkeypatch.setattr(worker, "emit", lambda job, message, *args: messages.append(message))
    events = [
        {
            "type": "apply_start",
            "hook": {
                "action": "delete",
                "resource": {"resource_type": "aws_instance", "addr": "module.windows.aws_instance.machine"},
            },
        },
        {
            "type": "apply_start",
            "hook": {
                "action": "delete",
                "resource": {
                    "resource_type": "aws_ec2_host",
                    "addr": "module.dedicated_host.aws_ec2_host.lab",
                },
            },
        },
        {
            "type": "apply_complete",
            "hook": {
                "action": "delete",
                "resource": {
                    "resource_type": "aws_ec2_host",
                    "addr": "module.dedicated_host.aws_ec2_host.lab",
                },
            },
        },
    ]
    script = "\n".join("print(" + repr(json.dumps(event)) + ")" for event in events)
    worker.run_command(
        [sys.executable, "-c", script], tmp_path, os.environ.copy(), "fixture", Redactor([script])
    )
    assert phases == ["terminating_windows", "releasing_host", "verifying_host_release"]
    assert any("independent cleanup verification" in message for message in messages)


def test_aws_debug_error_has_operation_and_request_id():
    error = ClientError(
        {
            "Error": {"Code": "AccessDenied", "Message": "Missing ec2:DescribeHosts"},
            "ResponseMetadata": {"HTTPStatusCode": 403, "RequestId": "request-fixture", "RetryAttempts": 0},
        },
        "DescribeHosts",
    )
    result = error_detail(error)
    assert all(
        value in result
        for value in [
            "AccessDenied",
            "ec2:DescribeHosts",
            "operation=DescribeHosts",
            "HTTP=403",
            "request-fixture",
        ]
    )
