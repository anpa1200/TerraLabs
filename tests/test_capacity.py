import datetime
import hashlib
import json
import shutil

import pytest
from botocore.exceptions import ClientError

from app import capacity, config, worker
from app.catalog import get_lab
from app.db import Deployment, Job, RunContext, Session

ACCOUNT = "123456789012"


class AWS:
    region_name = "us-east-1"

    def __init__(self, hosts=0, cpus=5):
        self.quotas = [
            {
                "QuotaName": "Running Dedicated m6in Hosts",
                "QuotaCode": "wrong-family",
                "Value": 100,
                "Adjustable": True,
            },
            {
                "QuotaName": "Running Dedicated m6i Hosts",
                "QuotaCode": "host-quota",
                "Value": hosts,
                "Adjustable": True,
            },
            {"QuotaName": capacity.STANDARD, "QuotaCode": "cpu-quota", "Value": cpus, "Adjustable": True},
        ]
        self.hosts, self.instances, self.history, self.requests = [], [], [], []
        self.error = None

    def client(self, service, **kwargs):
        assert service in {"ec2", "service-quotas", "sts"}
        return self

    def get_caller_identity(self):
        return {"Account": ACCOUNT}

    def list_service_quotas(self, **kw):
        assert kw["ServiceCode"] == "ec2"
        if self.error:
            raise self.error
        return (
            {"Quotas": self.quotas[1:]}
            if kw.get("NextToken")
            else {"Quotas": self.quotas[:1], "NextToken": "page-two"}
        )

    def list_requested_service_quota_change_history_by_quota(self, **kw):
        return {"RequestedQuotas": [r for r in self.history if r["QuotaCode"] == kw["QuotaCode"]]}

    def describe_hosts(self, **kw):
        return {"Hosts": self.hosts}

    def describe_instances(self, **kw):
        return {"Reservations": [{"Instances": self.instances}]}

    def describe_instance_types(self, **kw):
        return {
            "InstanceTypes": [
                {"InstanceType": t, "VCpuInfo": {"DefaultVCpus": 4 if t.endswith("xlarge") else 2}}
                for t in kw["InstanceTypes"]
            ]
        }

    def request_service_quota_increase(self, **kw):
        self.requests.append(kw)
        request = {
            "Id": "request-fixture",
            "QuotaCode": kw["QuotaCode"],
            "DesiredValue": kw["DesiredValue"],
            "Status": "PENDING",
            "Created": datetime.datetime.now(datetime.timezone.utc),
        }
        self.history.append(request)
        return {"RequestedQuota": request}


def values(variables):
    return {
        **variables,
        "aws_region": "us-east-1",
        "windows_instance_type": "m6i.large",
        "collector_instance_type": "m6i.xlarge",
    }


def host(identifier="h-own", state="available", family="m6i", owner=ACCOUNT):
    return {
        "HostId": identifier,
        "State": state,
        "HostProperties": {"InstanceFamily": family},
        "OwnerId": owner,
    }


def instance(identifier="i-own", type_="m6i.xlarge", tenancy="default", lifecycle=None):
    return {
        "InstanceId": identifier,
        "State": {"Name": "running"},
        "InstanceType": type_,
        "Placement": {"Tenancy": tenancy},
        "InstanceLifecycle": lifecycle,
    }


def test_exact_family_zero_limit_blocks_without_any_mutation(variables):
    aws = AWS()
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert not report["ready"]
    q = report["quotas"][0]
    assert q["code"] == "host-quota" and q["limit"] == 0 and q["required_total"] == 1
    assert report["quotas"][1]["status"] == "passed" and not aws.requests


def test_usage_and_headroom_exclude_released_other_family_and_shared_hosts(variables):
    aws = AWS(hosts=2, cpus=5)
    aws.hosts = [
        host(),
        host("h-released", "released"),
        host("h-other", family="m6in"),
        host("h-shared", owner="other-account"),
    ]
    aws.instances = [
        instance("i-used", "m6i.large"),
        instance("i-spot", lifecycle="spot"),
        instance("i-host", tenancy="host"),
    ]
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert report["quotas"][0]["used"] == 1 and report["quotas"][0]["status"] == "passed"
    assert report["quotas"][1]["used"] == 2 and report["quotas"][1]["required_total"] == 6
    assert not report["ready"]


def test_retry_reuses_owned_resources_but_replacement_needs_headroom(variables):
    aws = AWS(hosts=1, cpus=4)
    aws.hosts = [host()]
    aws.instances = [instance()]
    existing = {
        "resources": [
            {"id": "h-own", "type": "aws_ec2_host"},
            {"id": "i-own", "type": "aws_instance", "module": "module.collector"},
        ]
    }
    report = capacity.check_capacity(aws, values(variables), ACCOUNT, existing)
    assert report["ready"] and all(q["additional"] == 0 for q in report["quotas"])
    report = capacity.check_capacity(
        aws,
        values(variables),
        ACCOUNT,
        existing,
        [{"address": "module.dedicated_host.aws_ec2_host.lab", "action": "replace"}],
    )
    assert not report["ready"] and report["quotas"][0]["additional"] == 1


def test_unknown_quota_reads_fail_closed(variables):
    aws = AWS()
    aws.error = ClientError({"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "ListServiceQuotas")
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert not report["ready"] and all(q["status"] == "unknown" for q in report["quotas"])
    assert "AccessDenied" in report["quotas"][0]["error"]


def test_unclassifiable_allocated_host_blocks_usage_check(variables):
    aws = AWS(hosts=2)
    aws.hosts = [{"HostId": "h-unknown", "State": "pending", "HostProperties": {}}]
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert not report["ready"] and report["quotas"][0]["status"] == "unknown"


def test_unreadable_request_history_does_not_invent_requests_or_submit(variables, monkeypatch):
    aws = AWS(hosts=2)

    def denied(**kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "QuotaHistory")

    monkeypatch.setattr(aws, "list_requested_service_quota_change_history_by_quota", denied)
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert report["ready"] and "request_history_error" in report["quotas"][0]
    with pytest.raises(ClientError):
        capacity.request_increase(aws, report, "dedicated_hosts", 3)
    assert not aws.requests


@pytest.mark.parametrize(
    "body",
    [
        {"operation": "request-quota"},
        {"operation": "request-quota", "quota_key": "unrelated", "desired_value": 1},
        {"operation": "request-quota", "quota_key": "dedicated_hosts", "desired_value": True},
        {"operation": "request-quota", "quota_key": "dedicated_hosts", "desired_value": "1"},
        {"operation": "request-quota", "quota_key": "dedicated_hosts", "desired_value": 0},
    ],
)
def test_quota_request_api_rejects_invalid_inputs(client, deployment, body):
    assert client.post(f"/api/deployments/{deployment}/jobs", json=body).status_code == 422


def test_readiness_and_quota_requests_require_auth_and_share_job_lock(client, deployment):
    url = f"/api/deployments/{deployment}/jobs"
    assert (
        client.post(url, json={"operation": "check-prerequisites"}, headers={"Authorization": ""}).status_code
        == 401
    )
    assert client.post(url, json={"operation": "check-prerequisites"}).status_code == 202
    assert (
        client.post(
            url, json={"operation": "request-quota", "quota_key": "dedicated_hosts", "desired_value": 1}
        ).status_code
        == 409
    )


def test_explicit_quota_request_deduplicates_and_waits_for_applied_value(variables):
    aws = AWS()
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    result = capacity.request_increase(aws, report, "dedicated_hosts", 1)
    assert result["submitted"] and aws.requests == [
        {"ServiceCode": "ec2", "QuotaCode": "host-quota", "DesiredValue": 1, "SupportCaseAllowed": True}
    ]
    assert not capacity.request_increase(aws, report, "dedicated_hosts", 1)["submitted"]
    aws.history[0]["Status"] = "APPROVED"
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    assert (
        not report["ready"] and not capacity.request_increase(aws, report, "dedicated_hosts", 1)["submitted"]
    )
    aws.quotas[1]["Value"] = 1
    assert capacity.check_capacity(aws, values(variables), ACCOUNT)["ready"]


@pytest.mark.parametrize(
    "key,desired",
    [("unrelated", 1), ("dedicated_hosts", 0), ("dedicated_hosts", True), ("collector_vcpus", 5)],
)
def test_invalid_quota_requests_never_write(variables, key, desired):
    aws = AWS()
    report = capacity.check_capacity(aws, values(variables), ACCOUNT)
    with pytest.raises(ValueError):
        capacity.request_increase(aws, report, key, desired)
    assert not aws.requests


def test_state_snapshot_excludes_secrets_and_marks_taint(tmp_path):
    (tmp_path / "terraform.tfstate").write_text(
        json.dumps(
            {
                "version": 4,
                "resources": [
                    {
                        "mode": "managed",
                        "type": "aws_ec2_host",
                        "name": "lab",
                        "instances": [
                            {"status": "tainted", "attributes": {"id": "h-own", "user_data": "private-value"}}
                        ],
                    },
                    {
                        "mode": "managed",
                        "type": "random_password",
                        "name": "secret",
                        "instances": [{"attributes": {"result": "secret-value"}}],
                    },
                ],
            }
        )
    )
    snapshot = capacity.state_inventory(tmp_path)
    assert len(snapshot["resources"]) == 1 and snapshot["resources"][0]["tainted"]
    assert "private-value" not in json.dumps(snapshot) and "secret-value" not in json.dumps(snapshot)


@pytest.mark.parametrize("operation", ["plan", "apply"])
def test_quota_block_prevents_terraform_and_does_not_claim_cloud_apply(
    client, deployment, monkeypatch, operation
):
    if operation == "apply":
        with Session.begin() as s:
            d = s.get(Deployment, deployment)
            d.status = "planned"
            d.plan = {"digest": "saved", "changes": []}
    aws = AWS()
    monkeypatch.setattr(worker, "aws_session", lambda *_: aws)
    monkeypatch.setattr(worker, "preflight_aws", lambda *_: None)
    monkeypatch.setattr(
        worker, "run_command", lambda *a, **kw: pytest.fail("No Terraform invocation with blocked quotas")
    )
    response = client.post(
        f"/api/deployments/{deployment}/jobs", json={"operation": operation, "plan_digest": "saved"}
    )
    job = response.json()["id"]
    worker.claim()
    worker.execute(job)
    detail = client.get(f"/api/deployments/{deployment}").json()
    assert detail["status"] == "preflight_blocked" and not detail["cloud_activity_recorded"]
    assert not detail["workflow"]["prerequisites"]["ready"] and not aws.requests
    flow = client.get(f"/api/jobs/{job}/debug").json()["flow"]
    steps = {step["key"]: step for step in flow["steps"]}
    assert flow["status"] == "blocked" and steps["readiness"]["status"] == "blocked"
    assert steps["init"]["status"] == "not_run"
    assert (
        client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "discard"}).status_code == 202
    )


def test_quota_request_worker_keeps_existing_plan_and_never_applies(client, deployment, monkeypatch):
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "planned"
        d.plan = {"digest": "keep-plan"}
    aws = AWS()
    monkeypatch.setattr(worker, "aws_session", lambda *_: aws)
    monkeypatch.setattr(worker, "preflight_aws", lambda *_: None)
    monkeypatch.setattr(
        worker, "run_command", lambda *a, **kw: pytest.fail("Quota request must not run Terraform")
    )
    job = client.post(
        f"/api/deployments/{deployment}/jobs",
        json={"operation": "request-quota", "quota_key": "dedicated_hosts", "desired_value": 1},
    ).json()["id"]
    worker.claim()
    worker.execute(job)
    with Session() as s:
        assert s.get(Job, job).status == "succeeded"
        assert s.get(Deployment, deployment).plan["digest"] == "keep-plan"
        assert s.get(RunContext, job).report["quota_result"]["submitted"]
        assert (
            s.get(RunContext, job).report["prerequisites"]["quotas"][0]["requests"][0]["Status"] == "PENDING"
        )
    assert len(aws.requests) == 1


def test_apply_rechecks_quota_after_successful_saved_plan(client, deployment, monkeypatch):
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "planned"
        d.plan = {"digest": "saved", "changes": []}
        j = Job(deployment_id=deployment, operation="plan", status="succeeded")
        s.add(j)
        s.flush()
        s.add(RunContext(job_id=j.id, deployment_id=deployment, report={"prerequisites": {"ready": True}}))
    aws = AWS()
    monkeypatch.setattr(worker, "aws_session", lambda *_: aws)
    monkeypatch.setattr(worker, "preflight_aws", lambda *_: None)
    monkeypatch.setattr(
        worker, "run_command", lambda *a, **kw: pytest.fail("Stale quota success must not permit apply")
    )
    job = client.post(
        f"/api/deployments/{deployment}/jobs", json={"operation": "apply", "plan_digest": "saved"}
    ).json()["id"]
    worker.claim()
    worker.execute(job)
    with Session() as s:
        assert not s.get(RunContext, job).cloud_apply_started


def test_host_failure_saves_partial_resources_and_specific_guidance(client, deployment, monkeypatch):
    lab = get_lab("windows-standalone-aws")
    base = config.DATA / "deployments" / deployment
    shutil.copytree(config.CATALOG, base / "catalog", ignore=worker.ignore_catalog_files)
    shutil.copytree(base / "catalog", base / "work")
    root = base / "work" / lab["root_relative"]
    (root / "deployment.tfplan").write_bytes(b"plan-fixture")
    digest = hashlib.sha256(b"plan-fixture").hexdigest()
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status = "planned"
        d.plan = {"digest": digest, "changes": []}
    aws = AWS(hosts=1)
    monkeypatch.setattr(worker, "aws_session", lambda *_: aws)
    monkeypatch.setattr(worker, "preflight_aws", lambda *_: None)

    def terraform(args, *a, **kw):
        if args[1] == "apply":
            (root / "terraform.tfstate").write_text(
                json.dumps(
                    {
                        "version": 4,
                        "resources": [
                            {
                                "type": "aws_ec2_host",
                                "mode": "managed",
                                "name": "lab",
                                "module": "module.dedicated_host",
                                "instances": [{"attributes": {"id": "h-partial"}}],
                            }
                        ],
                    }
                )
            )
            raise RuntimeError("HostLimitExceeded: Your request is being validated. Allow up to 4 hours.")
        return ""

    monkeypatch.setattr(worker, "run_command", terraform)
    job = client.post(
        f"/api/deployments/{deployment}/jobs", json={"operation": "apply", "plan_digest": digest}
    ).json()["id"]
    worker.claim()
    worker.execute(job)
    data = client.get(f"/api/deployments/{deployment}").json()
    assert (
        data["cloud_activity_recorded"] and data["workflow"]["resources"]["resources"][0]["id"] == "h-partial"
    )
    assert "validating" in client.get(f"/api/jobs/{job}/debug").json()["next_step"]
    assert (
        client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "discard"}).status_code == 409
    )
