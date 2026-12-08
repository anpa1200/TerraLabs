"""Redeployment uses fresh state and reviewed inputs; no AWS calls are made here."""

import copy

import pytest
from sqlalchemy import select

from app import config, main, worker
from app.catalog import get_lab
from app.db import Cleanup, Deployment, Job, RedeployConfiguration, Session
from app.redeploy import remember_configuration
from app.security import decrypt, encrypt


def close_deployment(deployment, *, discarded=False, legacy=False):
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "discarded" if discarded else "cleanup_verified"
        d.variables, d.outputs, d.plan, d.readiness = encrypt({}), {}, {}, {}
        s.add(
            Cleanup(
                deployment_id=deployment,
                purged=True,
                inventory={
                    "region": "us-west-2",
                    "windows_profile": "windows11-byol",
                    "retained": [{"kind": "Source BYOL AMI", "id": "ami-0123456789abcdef0"}],
                },
                report={
                    "status": "not_deployed" if discarded else "verified",
                    "verified": not discarded,
                    "local_artifacts": "removed",
                },
            )
        )
        if legacy:
            s.delete(s.get(RedeployConfiguration, deployment))


def test_configuration_survives_purge_without_secrets_and_creates_independent_lab(
    client, deployment, connection, variables
):
    with Session() as s:
        saved = s.get(RedeployConfiguration, deployment)
        assert "availability_zone" not in saved.variables  # encrypted at rest
        settings = decrypt(saved.variables)
        assert "windows_admin_password" not in settings
        assert variables["windows_admin_password"] not in str(settings)
        assert settings["availability_zone"] == variables["availability_zone"]
    close_deployment(deployment)
    response = client.get(f"/api/deployments/{deployment}/redeploy-configuration")
    assert response.status_code == 200
    seed = response.json()
    assert seed["configuration_saved"] and not seed["warnings"]
    assert "windows_admin_password" not in seed["variables"]
    assert "windows_admin_password" in seed["sensitive_fields"]
    body = {
        "name": "Redeployed lab",
        "lab_id": seed["lab_id"],
        "connection_id": connection,
        "source_deployment_id": deployment,
        "revision": seed["revision"],
        "variables": seed["variables"],
    }
    assert client.post("/api/deployments", json=body).status_code == 422  # fresh password required
    body["variables"]["windows_admin_password"] = "Replacement-Fixture-Only!234"
    created = client.post("/api/deployments", json=body)
    assert created.status_code == 201
    child = created.json()["id"]
    assert child != deployment
    with Session() as s:
        original = s.get(Deployment, deployment)
        assert original.status == "cleanup_verified" and not decrypt(original.variables)
        assert s.get(Cleanup, deployment).report["verified"]
        new = s.get(Deployment, child)
        assert new.status == "draft" and not new.outputs and not new.plan
        assert new.revision == seed["revision"]
        assert decrypt(new.variables)["availability_zone"] == variables["availability_zone"]
        assert s.get(Cleanup, child) is None
        assert not list(s.scalars(select(Job)))  # creating a draft does not allocate or plan
        assert s.get(RedeployConfiguration, child).source_deployment_id == deployment
        assert "windows_admin_password" not in decrypt(s.get(RedeployConfiguration, child).variables)
    assert not (config.DATA / "deployments" / child).exists()
    assert client.post(f"/api/deployments/{child}/jobs", json={"operation": "apply"}).status_code == 409
    assert client.post(f"/api/deployments/{child}/jobs", json={"operation": "plan"}).status_code == 202
    assert client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).status_code == 409
    assert client.get(f"/api/deployments/{child}").json()["redeploy"]["source_deployment_id"] == deployment


@pytest.mark.parametrize("condition", ["active", "incomplete", "purging", "busy", "unverified"])
def test_redeploy_requires_completed_cleanup_and_idle_source(
    client, deployment, connection, variables, condition
):
    if condition != "active":
        close_deployment(deployment)
        with Session.begin() as s:
            d, cleanup = s.get(Deployment, deployment), s.get(Cleanup, deployment)
            if condition == "incomplete":
                d.status = "cleanup_incomplete"
            elif condition == "purging":
                cleanup.purged = False
                cleanup.inventory = {"purge_started": True}
            elif condition == "unverified":
                cleanup.report = {**cleanup.report, "verified": False}
            else:
                s.add(Job(deployment_id=deployment, operation="verify-cleanup", status="running"))
    assert client.get(f"/api/deployments/{deployment}/redeploy-configuration").status_code == 409
    result = client.post(
        "/api/deployments",
        json={
            "name": "Blocked clone",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "source_deployment_id": deployment,
            "variables": variables,
        },
    )
    assert result.status_code == 409
    with Session() as s:
        assert len(list(s.scalars(select(Deployment)))) == 1


def test_authentication_missing_source_and_catalog_changes(
    client, deployment, connection, variables, monkeypatch
):
    path = f"/api/deployments/{deployment}/redeploy-configuration"
    assert client.get(path, headers={"Authorization": ""}).status_code == 401
    assert client.get("/api/deployments/" + "0" * 32 + "/redeploy-configuration").status_code == 404
    close_deployment(deployment)
    current = copy.deepcopy(get_lab("windows-standalone-aws"))
    current["revision"] = "new-revision"
    # A previously public field becoming sensitive must not be returned on replay.
    next(v for v in current["variables"] if v["name"] == "windows_admin_username")["sensitive"] = True
    monkeypatch.setattr(main, "get_lab", lambda _: current)
    seed = client.get(path).json()
    assert "windows_admin_username" not in seed["variables"]
    assert any("catalog has changed" in w for w in seed["warnings"])
    assert any("now-sensitive" in w for w in seed["warnings"])
    response = client.post(
        "/api/deployments",
        json={
            "name": "Stale form",
            "lab_id": "windows-standalone-aws",
            "connection_id": connection,
            "source_deployment_id": deployment,
            "revision": "old-revision",
            "variables": variables,
        },
    )
    assert response.status_code == 409
    monkeypatch.setattr(main, "get_lab", lambda _: (_ for _ in ()).throw(ValueError("removed")))
    assert client.get(path).status_code == 409


def test_legacy_purge_uses_only_explicit_inventory_and_warns(client, deployment):
    close_deployment(deployment, legacy=True)
    response = client.get(f"/api/deployments/{deployment}/redeploy-configuration")
    assert response.status_code == 200
    seed = response.json()
    assert not seed["configuration_saved"]
    assert seed["variables"] == {
        "aws_region": "us-west-2",
        "windows_profile": "windows11-byol",
        "windows_ami_id": "ami-0123456789abcdef0",
    }
    assert any("cannot be recovered" in w for w in seed["warnings"])
    assert "image_prepared" not in seed["variables"]  # never invent a preparation confirmation
    assert client.get(f"/api/deployments/{deployment}").json()["redeploy"]["available"]


def test_discard_preserves_reusable_settings_and_clears_secret_inputs(client, deployment):
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True, exist_ok=True)
    (base / "placeholder.txt").write_text("local fixture")
    with Session.begin() as s:
        # Simulate an older installation: capture before purge using the unchanged schema.
        s.delete(s.get(RedeployConfiguration, deployment))
    worker.discard_undeployed(deployment, "fixture-job", base)
    assert not base.exists()
    with Session() as s:
        assert not decrypt(s.get(Deployment, deployment).variables)
        assert "windows_admin_password" not in decrypt(s.get(RedeployConfiguration, deployment).variables)
    assert client.get(f"/api/deployments/{deployment}/redeploy-configuration").status_code == 200


def test_unknown_original_schema_never_guesses_secret_classification(client, deployment, tmp_path):
    with Session.begin() as s:
        s.delete(s.get(RedeployConfiguration, deployment))
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.revision = "unavailable-original-schema"
        assert remember_configuration(s, d, snapshot=tmp_path / "missing") is None
    with Session() as s:
        assert s.get(RedeployConfiguration, deployment) is None
