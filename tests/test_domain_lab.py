"""Domain capacity, lifecycle and readiness contracts, with no AWS calls."""

import datetime
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.catalog import get_lab, validate_variables
from app.capacity import check_capacity
from app.configuration import CapacitySelection
from app.worker import verify_telemetry
from tests.test_capacity import AWS, ACCOUNT, instance
from tests.test_kibana_dashboards import Kibana, collect_status, ensure_dashboards, definitions
from tests.test_placement import AWS as PlacementAWS
from app import placement


VALUES = {
    "lab_id": "windows-domain-aws",
    "aws_region": "us-east-1",
    "dc_instance_type": "m6i.large",
    "windows_instance_type": "m6i.large",
    "collector_instance_type": "m6i.xlarge",
}


def test_domain_catalog_and_secret_inputs():
    lab = get_lab("windows-domain-aws")
    resolved = validate_variables(
        lab,
        {
            "availability_zone": "us-east-1b",
            "admin_allowed_cidr": "203.0.113.4/32",
            "windows_admin_password": "Fixture-Only-Password!123",
        },
    )
    assert not lab["host_first"] and lab["aws_readiness"]
    assert resolved["windows_profile"] == "windows-server-2025"
    assert resolved["domain_name"] == "terralabs.test"
    assert "windows_ami_id" not in resolved
    assert next(v for v in lab["variables"] if v["name"] == "windows_admin_password")["sensitive"]
    assert lab["guide"]["architecture"]["views"][0]["nodes"]


def test_domain_selection_cannot_silently_omit_dc():
    assert CapacitySelection(**VALUES).dc_instance_type == "m6i.large"
    for values in (
        {k: v for k, v in VALUES.items() if k != "dc_instance_type"},
        {**VALUES, "lab_id": "windows-standalone-aws"},
    ):
        with pytest.raises(ValidationError):
            CapacitySelection(**values)


def test_domain_quota_covers_three_vms_and_ignores_zero_host_limit():
    aws = AWS(hosts=0, cpus=7)
    aws.describe_hosts = lambda **_: pytest.fail("Domain lab must not read Dedicated Hosts")
    report = check_capacity(aws, VALUES, ACCOUNT)
    assert not report["ready"] and len(report["quotas"]) == 1
    assert report["quotas"][0]["additional"] == 8
    aws.quotas[-1]["Value"] = 8
    assert check_capacity(aws, VALUES, ACCOUNT)["ready"]


def test_domain_retry_and_replacement_capacity():
    aws = AWS(hosts=0, cpus=8)
    aws.instances = [
        instance("i-dc", "m6i.large"),
        instance("i-windows", "m6i.large"),
        instance("i-collector", "m6i.xlarge"),
    ]
    modules = {
        "dc": 'module.domain_windows["dc"]',
        "windows": 'module.domain_windows["windows"]',
        "collector": "module.collector",
    }
    existing = {
        "resources": [
            {"id": "i-" + role, "type": "aws_instance", "module": module} for role, module in modules.items()
        ]
    }
    report = check_capacity(aws, VALUES, ACCOUNT, existing)
    assert report["ready"] and report["quotas"][0]["additional"] == 0
    replaced = check_capacity(
        aws,
        VALUES,
        ACCOUNT,
        existing,
        [{"address": 'module.domain_windows["dc"].aws_instance.machine', "action": "replace"}],
    )
    assert not replaced["ready"] and replaced["quotas"][0]["required_total"] == 10


def test_domain_placement_checks_dc_offering_without_host_requirement(monkeypatch):
    aws = PlacementAWS()
    aws.describe_instance_types = lambda **kw: {
        "InstanceTypes": [{"InstanceType": t, "DedicatedHostsSupported": False} for t in kw["InstanceTypes"]]
    }
    aws.describe_instance_type_offerings = lambda **kw: {
        "InstanceTypeOfferings": [
            {"Location": "us-east-1a", "InstanceType": t} for t in ["m6i.large", "m6i.xlarge"]
        ]
        + [{"Location": "us-east-1b", "InstanceType": t} for t in ["m6i.large", "m6i.xlarge", "m6i.2xlarge"]]
    }
    monkeypatch.setattr(placement.boto3, "Session", lambda **_: aws)
    result = placement.discover_placement(
        {"access_key_id": "fixture", "secret_access_key": "fixture"},
        ACCOUNT,
        "us-east-1",
        "m6i.large",
        "m6i.xlarge",
        "m6i.2xlarge",
    )
    assert [z["compatible"] for z in result["zones"]] == [False, True]
    assert result["zones"][0]["missing_instance_types"] == ["m6i.2xlarge"]
    assert "capacity_history" not in result


def test_domain_readiness_requires_each_identity_and_ingestion(client, monkeypatch):
    monkeypatch.setattr("app.worker.emit", lambda *args: None)
    outputs = {
        "artifact_bucket": "fixture",
        "lab_id": "domain-fixture",
        "telemetry_profile": "domain",
        "telemetry_hosts": {"dc": "DC01", "windows": "WIN01"},
    }
    reports = {
        role: {"status": "ready", "host": name, "lab_id": "domain-fixture", "domain": {"ready": True}}
        for role, name in outputs["telemetry_hosts"].items()
    }
    reports["collector"] = {
        "status": "ready",
        "channels": {"security": True, "sysmon": True, "defender": True},
        "hosts": {"dc": {"ready": True}, "windows": {"ready": True}},
    }
    stale = set()

    def get_object(**kw):
        role = kw["Key"].split("/")[1].split(".")[0]
        return {
            "Body": SimpleNamespace(read=lambda _: json.dumps(reports[role]).encode()),
            "LastModified": datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(seconds=600 if role in stale else 0),
        }

    session = SimpleNamespace(client=lambda _: SimpleNamespace(get_object=get_object))
    assert verify_telemetry(session, outputs, "fixture")["ready"]
    for role in ("dc", "windows"):
        stale.add(role)
        assert not verify_telemetry(session, outputs, "fixture")["ready"]
        stale.clear()
        reports[role]["domain"]["ready"] = False
        assert not verify_telemetry(session, outputs, "fixture")["ready"]
        reports[role]["domain"]["ready"] = True
        reports["collector"]["hosts"][role]["ready"] = False
        assert not verify_telemetry(session, outputs, "fixture")["ready"]
        reports["collector"]["hosts"][role]["ready"] = True
    reports["dc"]["host"] = "OTHER-DC"
    assert not verify_telemetry(session, outputs, "fixture")["ready"]


def test_domain_dashboards_and_telemetry_gaps_are_host_scoped():
    api = Kibana()
    created = ensure_dashboards(api.request, "domain-fixture", "domain")
    assert len(created) == 4
    assert len(definitions("standalone-fixture")) == 2
    settings = {
        "lab_id": "domain-fixture",
        "telemetry_profile": "domain",
        "expected_hosts": {"dc": {"name": "DC01"}, "windows": {"name": "WIN01"}},
    }
    missing = None
    missing_source = "sysmon"
    bad_events = 0

    def request(path, body=None, method=None, port=9200):
        if path.endswith("/_count"):
            filters = body["query"]["bool"]["filter"]
            if any("tags.keyword" in entry.get("terms", {}) for entry in filters):
                return {"count": bad_events}
            if (
                missing
                and {"term": {"host.name": missing}} in filters
                and {"term": {"event.dataset": "windows." + missing_source}} in filters
            ):
                return {"count": 0}
            return {"count": 44}
        return api.request(path, body, method, port)

    assert collect_status(settings, request)["status"] == "ready"
    for missing in ("DC01", "WIN01"):
        report = collect_status(settings, request)
        assert report["status"] == "configuring"
        role = "dc" if missing == "DC01" else "windows"
        assert not report["hosts"][role]["ready"]
    for missing, missing_source in (
        ("DC01", "dns_debug"),
        ("DC01", "firewall"),
        ("WIN01", "powershell_transcript"),
    ):
        report = collect_status(settings, request)
        assert report["status"] == "configuring"
        role = "dc" if missing == "DC01" else "windows"
        assert not report["hosts"][role]["evidence"][missing_source]
    missing = None
    bad_events = 1
    report = collect_status(settings, request)
    assert report["status"] == "configuring"
    assert all(not host["evidence"]["normalization_ok"] for host in report["hosts"].values())
    ensure_dashboards(api.request, "domain-fixture", "domain")
    assert len(api.writes) == 4


def test_domain_quota_api_rejects_missing_dc(client, connection):
    response = client.get(
        f"/api/connections/{connection}/quotas",
        params={k: v for k, v in VALUES.items() if k != "dc_instance_type"},
    )
    assert response.status_code == 422
