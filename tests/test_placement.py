from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from app import placement
from app.db import Connection, Session


class AWS:
    def __init__(self):
        self.account = "123456789012"
        self.error = None
        self.calls = []
        self.regions = [
            {"RegionName": "us-east-1", "OptInStatus": "opt-in-not-required"},
            {"RegionName": "eu-central-2", "OptInStatus": "opted-in"},
            {"RegionName": "ap-east-1", "OptInStatus": "not-opted-in"},
            {"RegionName": "eu-south-2"},
        ]
        base = {
            "RegionName": "us-east-1",
            "ZoneType": "availability-zone",
            "State": "available",
            "OptInStatus": "opt-in-not-required",
            "ZoneName": "us-east-1a",
            "ZoneId": "use1-az4",
        }
        self.zones = [
            base,
            {**base, "ZoneName": "us-east-1b", "ZoneId": "use1-az1"},
            {**base, "ZoneName": "us-east-1c", "State": "unavailable"},
            {**base, "ZoneName": "us-east-1d", "State": "constrained"},
            {**base, "ZoneName": "us-east-1e", "OptInStatus": "not-opted-in"},
            {**base, "ZoneName": "us-east-1-local-1a", "ZoneType": "local-zone"},
            {**base, "ZoneName": "us-west-2a", "RegionName": "us-west-2"},
        ]

    def client(self, service, **kwargs):
        self.calls.append((service, kwargs.get("region_name")))
        if service == "sts":
            return SimpleNamespace(get_caller_identity=lambda: {"Account": self.account})
        assert service == "ec2"
        return self

    def describe_regions(self, **kwargs):
        assert kwargs == {"AllRegions": True}
        if self.error:
            raise self.error
        return {"Regions": self.regions}

    def describe_availability_zones(self, **kwargs):
        assert kwargs == {
            "AllAvailabilityZones": False,
            "Filters": [{"Name": "zone-type", "Values": ["availability-zone"]}],
        }
        return {"AvailabilityZones": self.zones}


@pytest.fixture
def aws(monkeypatch):
    sdk = AWS()
    monkeypatch.setattr(placement.boto3, "Session", lambda **_: sdk)
    return sdk


def test_region_discovery_binds_account_and_filters_unconfirmed_regions(client, connection, aws):
    response = client.get(f"/api/connections/{connection}/placement")
    assert response.status_code == 200
    result = response.json()
    assert [r["name"] for r in result["regions"]] == ["eu-central-2", "us-east-1"]
    assert result["excluded_regions"] == 2 and result["zones"] == []
    assert result["checked_at"] and result["account"] == aws.account
    assert aws.calls == [("sts", None), ("ec2", None)]
    with Session() as s:
        assert s.get(Connection, connection).account == aws.account


def test_zones_are_available_standard_zones_in_the_selected_region(client, connection, aws):
    result = client.get(f"/api/connections/{connection}/placement?region=us-east-1").json()
    assert result["zones"] == [
        {"name": "us-east-1a", "id": "use1-az4"},
        {"name": "us-east-1b", "id": "use1-az1"},
    ]
    assert result["excluded_zones"] == 5
    assert aws.calls[-1] == ("ec2", "us-east-1")


@pytest.mark.parametrize("region", ["ap-east-1", "eu-south-2", "us-nowhere-99"])
def test_disabled_or_unknown_region_never_creates_a_regional_client(client, connection, aws, region):
    response = client.get(f"/api/connections/{connection}/placement", params={"region": region})
    assert response.status_code == 400 and "not enabled" in response.json()["detail"]
    assert all(region is None for _, region in aws.calls)


def test_mismatched_account_stops_before_ec2_reads(client, connection, aws):
    with Session.begin() as s:
        s.get(Connection, connection).account = "999999999999"
    assert client.get(f"/api/connections/{connection}/placement").status_code == 409
    assert aws.calls == [("sts", None)]


def test_placement_requires_auth_and_valid_connection_and_region(client, connection, aws):
    url = f"/api/connections/{connection}/placement"
    assert client.get(url, headers={"Authorization": ""}).status_code == 401
    assert client.get("/api/connections/missing/placement").status_code == 404
    assert client.get(url, params={"region": "http://localhost"}).status_code == 422
    assert not aws.calls


def test_permission_error_includes_recovery_and_request_id_without_credentials(client, connection, aws):
    aws.error = ClientError(
        {
            "Error": {"Code": "UnauthorizedOperation", "Message": "Denied for " + "s" * 40},
            "ResponseMetadata": {"RequestId": "fixture-request-id"},
        },
        "DescribeRegions",
    )
    response = client.get(f"/api/connections/{connection}/placement")
    assert response.status_code == 502
    assert "UnauthorizedOperation" in response.text and "fixture-request-id" in response.text
    assert "ec2:DescribeRegions" in response.text and "s" * 40 not in response.text


def test_empty_results_are_not_replaced_with_static_fallbacks(client, connection, aws):
    aws.zones = []
    assert client.get(f"/api/connections/{connection}/placement?region=us-east-1").json()["zones"] == []
    aws.regions = []
    assert client.get(f"/api/connections/{connection}/placement").json()["regions"] == []
