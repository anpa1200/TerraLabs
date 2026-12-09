import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.db import Cleanup, Connection, Deployment, Job, Session
from app.security import decrypt, encrypt
from app.worker import claim, plan_summary


def test_private_api_and_public_health(client):
    assert client.get("/healthz", headers={"Authorization": ""}).status_code == 200
    assert client.get("/api/catalog", headers={"Authorization": ""}).status_code == 401
    assert client.get("/").headers["content-security-policy"].startswith("default-src 'self'")


def test_catalog_uses_terraform_variables(client):
    lab = next(lab for lab in client.get("/api/catalog").json() if lab["id"] == "windows-standalone-aws")
    declarations = {v["name"]: v for v in lab["variables"]}
    assert declarations["windows_admin_password"]["required"]
    assert declarations["windows_admin_password"]["sensitive"]
    assert "default" not in declarations["windows_admin_password"]
    assert declarations["log_retention_days"]["default"] == 7
    assert "root_path" not in lab


def test_secrets_not_returned_or_stored_in_plaintext(client, connection, deployment):
    with Session() as s:
        conn = s.get(Connection, connection)
        assert "temporary-token-value" not in conn.credentials
        assert decrypt(conn.credentials)["session_token"] == "temporary-token-value"
        d = s.get(Deployment, deployment)
        assert "Sample-Test-Only" not in d.variables
    assert "temporary-token-value" not in client.get("/api/connections").text
    assert "Sample-Test-Only" not in client.get("/api/deployments/" + deployment).text


def test_validation_error_does_not_echo_secret(client):
    secret = "short-secret"
    response = client.post(
        "/api/connections", json={"name": "test", "access_key_id": "A" * 20, "secret_access_key": secret}
    )
    assert response.status_code == 422
    assert secret not in response.text


def test_missing_and_unknown_inputs_rejected(client, connection, variables):
    for bad in (
        {},
        {**variables, "unsupported_flag": True},
        {**variables, "image_prepared": False},
        {**variables, "log_retention_days": True},
    ):
        response = client.post(
            "/api/deployments",
            json={
                "name": "test",
                "lab_id": "windows-standalone-aws",
                "connection_id": connection,
                "variables": bad,
            },
        )
        assert response.status_code == 422


def test_independent_deployments(client, connection, variables, deployment):
    other = client.post(
        "/api/deployments",
        json={
            "name": "Another",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "variables": variables,
        },
    ).json()["id"]
    assert other != deployment
    assert client.post(f"/api/deployments/{other}/jobs", json={"operation": "plan"}).status_code == 202
    assert client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).status_code == 202


def test_one_active_job_per_deployment(client, deployment):
    first = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"})
    assert first.status_code == 202
    assert (
        client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "destroy-plan"}).status_code
        == 409
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim(), range(2)))
    assert sum(r is not None for r in results) == 1


def test_apply_requires_matching_saved_plan(client, deployment):
    assert client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "apply"}).status_code == 409
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "planned"
        d.plan = {"digest": "abc"}
    assert (
        client.post(
            f"/api/deployments/{deployment}/jobs", json={"operation": "apply", "plan_digest": "wrong"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/deployments/{deployment}/jobs", json={"operation": "apply", "plan_digest": "abc"}
        ).status_code
        == 202
    )


def test_destroy_requires_destroy_plan(client, deployment):
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "planned"
        d.plan = {"digest": "abc"}
    assert (
        client.post(
            f"/api/deployments/{deployment}/jobs", json={"operation": "destroy", "plan_digest": "abc"}
        ).status_code
        == 409
    )


def test_plan_summary_never_exposes_values():
    plan = {
        "terraform_version": "1.17.3",
        "resource_changes": [
            {
                "address": "random_password.test",
                "change": {"actions": ["create"], "after": {"password": "do-not-leak"}},
            }
        ],
    }
    summary = plan_summary(plan, "hash", "plan")
    assert summary["counts"]["create"] == 1
    assert "do-not-leak" not in json.dumps(summary)


def test_recovery_is_explicit_and_clears_plan(client, deployment):
    job = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).json()["id"]
    claim()
    assert client.post(f"/api/jobs/{job}/recover", json={"runner_stopped": False}).status_code == 409
    assert client.post(f"/api/jobs/{job}/recover", json={"runner_stopped": True}).status_code == 200
    with Session() as s:
        assert s.get(Job, job).status == "interrupted"
        assert s.get(Deployment, deployment).status == "interrupted"


def test_no_terraform_runs_in_api(client, deployment):
    job = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).json()["id"]
    with Session() as s:
        assert s.get(Job, job).status == "queued"
        assert len(list(s.scalars(select(Job)))) == 1


def test_host_is_created_by_new_deployment_and_legacy_ownership_survives_purge(client, deployment):
    lab = next(lab for lab in client.get("/api/catalog").json() if lab["id"] == "windows-standalone-aws")
    assert "dedicated_host_id" not in {v["name"] for v in lab["variables"]}
    assert lab["deployment_notice"]["title"] == "One Dedicated Host per deployment"
    assert client.get(f"/api/deployments/{deployment}").json()["dedicated_host_ownership"] == "deployment"
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.variables = encrypt({**decrypt(d.variables), "dedicated_host_id": "h-legacy"})
    assert client.get(f"/api/deployments/{deployment}").json()["dedicated_host_ownership"] == "external"

    with Session.begin() as s:
        s.get(Deployment, deployment).variables = encrypt({})
        s.add(
            Cleanup(
                deployment_id=deployment,
                inventory={"retained": [{"kind": "Dedicated Host", "id": "h-legacy"}]},
                purged=True,
            )
        )
    assert client.get(f"/api/deployments/{deployment}").json()["dedicated_host_ownership"] == "external"


def test_server_option_requires_no_custom_image_and_keeps_dedicated_host(client, connection, variables):
    variables.pop("windows_ami_id")
    variables.pop("image_prepared")
    variables["windows_profile"] = "windows-server-2025"
    response = client.post(
        "/api/deployments",
        json={
            "name": "AWS Server fixture",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "variables": variables,
        },
    )
    assert response.status_code == 201, response.text
    detail = client.get("/api/deployments/" + response.json()["id"]).json()
    assert (
        detail["windows_profile"] == "windows-server-2025"
        and detail["dedicated_host_ownership"] == "deployment"
    )
    with Session() as s:
        values = decrypt(s.get(Deployment, response.json()["id"]).variables)
        assert values["windows_ami_id"] == "" and values["image_prepared"] is False
