import pytest
from botocore.exceptions import ClientError
from sqlalchemy import select, func

from app import placement
from app.db import Connection, Deployment, Job, Session
from tests.test_capacity import AWS

VALUES = {
    "lab_id": "windows-standalone-aws",
    "aws_region": "us-east-1",
    "windows_instance_type": "m6i.large",
    "collector_instance_type": "m6i.xlarge",
}


@pytest.fixture
def aws(monkeypatch):
    sdk = AWS()
    sdk.describe_regions = lambda **kw: {
        "Regions": [{"RegionName": "us-east-1", "OptInStatus": "opt-in-not-required"}]
    }
    monkeypatch.setattr(placement.boto3, "Session", lambda **_: sdk)
    return sdk


def test_configuration_read_checks_do_not_create_jobs_or_deployments(client, connection, aws):
    response = client.get(f"/api/connections/{connection}/quotas", params=VALUES)
    assert response.status_code == 200
    report = response.json()
    assert not report["ready"] and report["selection"] == VALUES
    assert report["quotas"][0]["required_total"] == 1 and report["quotas"][0]["limit"] == 0
    assert not aws.requests
    with Session() as s:
        assert not s.scalar(select(func.count()).select_from(Deployment))
        assert not s.scalar(select(func.count()).select_from(Job))
        assert s.get(Connection, connection).account == "123456789012"


def test_configuration_request_is_explicit_rechecked_and_deduplicated(client, connection, aws):
    url = f"/api/connections/{connection}/quota-requests"
    body = {**VALUES, "quota_key": "dedicated_hosts", "desired_value": 1}
    assert not aws.requests
    result = client.post(url, json=body).json()
    assert result["quota_result"]["submitted"] and len(aws.requests) == 1
    assert result["quotas"][0]["requests"][0]["Status"] == "PENDING"
    assert not result["ready"]
    assert not client.post(url, json=body).json()["quota_result"]["submitted"] and len(aws.requests) == 1
    aws.history[0]["Status"] = "APPROVED"
    assert not client.get(f"/api/connections/{connection}/quotas", params=VALUES).json()["ready"]
    aws.quotas[1]["Value"] = 1
    assert client.get(f"/api/connections/{connection}/quotas", params=VALUES).json()["ready"]
    with Session() as s:
        assert not s.scalar(select(func.count()).select_from(Deployment))
        assert not s.scalar(select(func.count()).select_from(Job))


def test_request_rejects_total_that_is_no_longer_an_increase(client, connection, aws):
    aws.quotas[1]["Value"] = 1
    response = client.post(
        f"/api/connections/{connection}/quota-requests",
        json={**VALUES, "quota_key": "dedicated_hosts", "desired_value": 1},
    )
    assert response.status_code == 400 and not aws.requests


@pytest.mark.parametrize(
    "extra",
    [
        {"desired_value": True},
        {"desired_value": 0},
        {"desired_value": "1"},
        {"quota_key": "arbitrary"},
        {"lab_id": "multi-endpoint"},
        {"aws_region": "http://localhost"},
        {"windows_instance_type": "invalid"},
        {"quota_code": "attacker-chosen"},
    ],
)
def test_invalid_request_never_reaches_aws(client, connection, aws, extra):
    response = client.post(
        f"/api/connections/{connection}/quota-requests",
        json={**VALUES, "quota_key": "dedicated_hosts", "desired_value": 1, **extra},
    )
    assert response.status_code == 422 and not aws.requests


def test_auth_account_and_disabled_region_protection(client, connection, aws):
    url = f"/api/connections/{connection}"
    assert client.get(url + "/quotas", params=VALUES, headers={"Authorization": ""}).status_code == 401
    assert (
        client.post(
            url + "/quota-requests",
            json={**VALUES, "quota_key": "dedicated_hosts", "desired_value": 1},
            headers={"Authorization": ""},
        ).status_code
        == 401
    )
    assert client.get(url + "/quotas", params={**VALUES, "aws_region": "ap-east-1"}).status_code == 400
    with Session.begin() as s:
        s.get(Connection, connection).account = "999999999999"
    assert client.get(url + "/quotas", params=VALUES).status_code == 409
    assert not aws.requests


def test_request_failure_is_redacted_and_does_not_create_lab(client, connection, aws, monkeypatch):
    def denied(**kwargs):
        raise ClientError(
            {
                "Error": {"Code": "AccessDeniedException", "Message": "Denied " + "s" * 40},
                "ResponseMetadata": {"RequestId": "quota-fixture-id"},
            },
            "RequestServiceQuotaIncrease",
        )

    monkeypatch.setattr(aws, "request_service_quota_increase", denied)
    response = client.post(
        f"/api/connections/{connection}/quota-requests",
        json={**VALUES, "quota_key": "dedicated_hosts", "desired_value": 1},
    )
    assert response.status_code == 502
    assert (
        "quota-fixture-id" in response.text
        and "AccessDeniedException" in response.text
        and "s" * 40 not in response.text
    )
    with Session() as s:
        assert not s.scalar(select(func.count()).select_from(Deployment))
