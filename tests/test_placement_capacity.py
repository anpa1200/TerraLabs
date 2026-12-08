import datetime as dt
import json

import pytest
from botocore.exceptions import ClientError

from app import placement
from app.db import now
from tests.test_placement import AWS as RegionAWS


class AWS(RegionAWS):
    def __init__(self):
        super().__init__()
        self.host_supported = True
        self.offerings = [
            {"Location": "us-east-1a", "InstanceType": "m6i.large"},
            {"Location": "us-east-1b", "InstanceType": "m6i.large"},
            {"Location": "us-east-1b", "InstanceType": "m6i.xlarge"},
        ]
        self.events = []
        self.history_error = None
        self.offering_error = None
        self.offering_pages = False
        self.tokens = []

    def client(self, service, **kwargs):
        if service == "cloudtrail":
            self.calls.append((service, kwargs.get("region_name")))
            return self
        return super().client(service, **kwargs)

    def describe_instance_types(self, **kwargs):
        return {
            "InstanceTypes": [
                {"InstanceType": t, "DedicatedHostsSupported": self.host_supported}
                for t in kwargs["InstanceTypes"]
            ]
        }

    def describe_instance_type_offerings(self, **kwargs):
        assert kwargs["LocationType"] == "availability-zone"
        assert kwargs["Filters"] == [{"Name": "instance-type", "Values": ["m6i.large", "m6i.xlarge"]}]
        if self.offering_error:
            raise self.offering_error
        token = kwargs.get("NextToken")
        self.tokens.append(token)
        if self.offering_pages and not token:
            return {"InstanceTypeOfferings": self.offerings[:1], "NextToken": "page-2"}
        return {"InstanceTypeOfferings": self.offerings[1:] if token else self.offerings}

    def lookup_events(self, **kwargs):
        assert kwargs["LookupAttributes"] == [
            {"AttributeKey": "EventName", "AttributeValue": "AllocateHosts"}
        ]
        assert kwargs["MaxResults"] == 50
        if self.history_error:
            raise self.history_error
        return {"Events": self.events}


def event(zone="us-east-1a", minutes=2, account="123456789012", target="m6i.large", success=False):
    value = {
        "recipientAccountId": account,
        "awsRegion": "us-east-1",
        "eventName": "AllocateHosts",
        "requestID": "fixture-request",
        "requestParameters": {"availabilityZone": zone, "instanceType": target} if success else None,
    }
    if not success:
        value.update(
            errorCode="Client.InsufficientHostCapacity",
            errorMessage=f"We currently do not have sufficient {target} capacity in the Availability Zone you requested ({zone}). You can currently get {target} capacity by specifying us-east-1b, us-east-1c, eu-west-1a in your request.",
        )
    return {"EventTime": now() - dt.timedelta(minutes=minutes), "CloudTrailEvent": json.dumps(value)}


@pytest.fixture
def aws(monkeypatch):
    sdk = AWS()
    monkeypatch.setattr(placement.boto3, "Session", lambda **_: sdk)
    return sdk


def lookup(client, connection, **kwargs):
    return client.get(
        f"/api/connections/{connection}/placement",
        params={
            "region": "us-east-1",
            "windows_instance_type": "m6i.large",
            "collector_instance_type": "m6i.xlarge",
            **kwargs,
        },
    )


def test_both_instance_types_are_required_and_offerings_are_paginated(client, connection, aws):
    aws.offering_pages = True
    result = lookup(client, connection).json()
    zones = {z["name"]: z for z in result["zones"]}
    assert zones["us-east-1b"]["compatible"]
    assert not zones["us-east-1a"]["compatible"]
    assert zones["us-east-1a"]["missing_instance_types"] == ["m6i.xlarge"]
    assert aws.tokens == [None, "page-2"]
    assert all(z["capacity"]["status"] == "unknown" for z in zones.values())


def test_capacity_error_hints_are_attributed_sorted_and_never_current_capacity_claims(
    client, connection, aws
):
    aws.offerings.append({"Location": "us-east-1a", "InstanceType": "m6i.xlarge"})
    aws.events = [event()]
    result = lookup(client, connection).json()
    assert [z["name"] for z in result["zones"]] == ["us-east-1b", "us-east-1a"]
    assert result["zones"][0]["capacity"]["status"] == "aws_suggested"
    assert result["zones"][1]["capacity"]["status"] == "recent_failure"
    assert result["zones"][1]["compatible"]  # Historical failure does not imply the type is unsupported.
    assert result["capacity_history"]["events"][0]["suggested_zones"] == ["us-east-1b", "us-east-1c"]
    assert "do not reserve or guarantee" in result["capacity_history"]["detail"]


@pytest.mark.parametrize(
    "record",
    [
        event(minutes=65),
        event(account="999999999999"),
        event(target="m5.large"),
        {"CloudTrailEvent": "invalid"},
    ],
)
def test_old_unrelated_or_unattributable_history_does_not_become_guidance(client, connection, aws, record):
    aws.events = [record]
    result = lookup(client, connection).json()
    assert result["capacity_history"]["events"] == []


def test_newer_allocation_success_supersedes_older_failure(client, connection, aws):
    aws.events = [event(minutes=8), event(minutes=1, success=True)]
    result = lookup(client, connection).json()
    zones = {z["name"]: z for z in result["zones"]}
    assert zones["us-east-1a"]["capacity"]["status"] == "recent_success"
    assert zones["us-east-1b"]["capacity"]["status"] == "unknown"


def test_history_denial_is_explicit_but_type_offerings_remain_usable_and_redacted(client, connection, aws):
    aws.history_error = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Denied " + "s" * 40}}, "LookupEvents"
    )
    response = lookup(client, connection)
    assert response.status_code == 200 and "s" * 40 not in response.text
    result = response.json()
    assert result["capacity_history"]["status"] == "unavailable"
    assert "cloudtrail:LookupEvents" in result["capacity_history"]["detail"]
    assert any(z["compatible"] for z in result["zones"])


def test_offering_denial_blocks_placement_instead_of_guessing(client, connection, aws):
    aws.offering_error = ClientError(
        {"Error": {"Code": "UnauthorizedOperation"}}, "DescribeInstanceTypeOfferings"
    )
    response = lookup(client, connection)
    assert response.status_code == 502 and "ec2:DescribeInstanceTypeOfferings" in response.text


def test_non_dedicated_host_type_has_no_compatible_zones(client, connection, aws):
    aws.host_supported = False
    result = lookup(client, connection).json()
    assert all(not z["compatible"] and not z["dedicated_hosts_supported"] for z in result["zones"])


def test_partial_or_invalid_type_selection_is_rejected(client, connection, aws):
    url = f"/api/connections/{connection}/placement"
    assert (
        client.get(url, params={"region": "us-east-1", "windows_instance_type": "m6i.large"}).status_code
        == 400
    )
    assert lookup(client, connection, collector_instance_type="invalid").status_code == 422
