"""Cleanup tests use synthetic state and mocked AWS APIs; never live cloud deletion."""

import copy
import hashlib
import json
import shutil
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from app import cleanup, config, worker
from app.catalog import get_lab
from app.db import Cleanup, Connection, Deployment, Job, RedeployConfiguration, RunContext, Session
from app.security import decrypt

ACCOUNT = "123456789012"
NAMESPACE = "winlab-a1b2c3d4"
EMPTY = {"values": {"root_module": {}}}


def row(kind, identifier, **values):
    return {
        "mode": "managed",
        "type": kind,
        "address": kind + ".test",
        "values": {"id": identifier, **values},
    }


def state(*rows):
    return {
        "values": {
            "root_module": {"child_modules": [{"resources": list(rows)}]},
            "outputs": {"lab_id": {"value": NAMESPACE}},
        }
    }


def inventory():
    return {
        "version": 1,
        "account": ACCOUNT,
        "region": "us-east-1",
        "namespace": NAMESPACE,
        "captured": True,
        "resources": [{"kind": "aws_ebs_volume", "id": "vol-0123456789abcdef0", "source": "fixture"}],
        "unsupported": [],
        "pre_destroy_checks": [{"check": "fixture capture", "status": "checked"}],
        "retained": [],
    }


class FakeAWS:
    """Strict read-only fake: any unexpected mutation/API raises immediately."""

    region_name = "us-east-1"

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def client(self, service, **kwargs):
        return self

    def get_paginator(self, operation):
        assert operation in {"list_roles", "list_instance_profiles"}
        return SimpleNamespace(paginate=lambda: [getattr(self, operation)()])

    def __getattr__(self, operation):
        collections = {value[0]: value[2] for value in cleanup.EC2.values()}
        collections.update(
            list_snapshots_in_recycle_bin="Snapshots",
            list_images_in_recycle_bin="Images",
            list_buckets="Buckets",
            describe_parameters="Parameters",
            list_roles="Roles",
            list_instance_profiles="InstanceProfiles",
            get_resources="ResourceTagMappingList",
        )
        assert operation in {*collections, "get_caller_identity", "get_role", "get_instance_profile"}, (
            operation
        )

        def call(**kwargs):
            self.calls.append((operation, kwargs))
            response = self.responses.get(operation)
            if callable(response):
                return response(kwargs)
            if isinstance(response, Exception):
                raise response
            if response is not None:
                return response
            if operation == "get_caller_identity":
                return {"Account": ACCOUNT}
            if operation in {"get_role", "get_instance_profile"}:
                raise ClientError({"Error": {"Code": "NoSuchEntity"}}, operation)
            return {collections[operation]: []}

        return call


def test_inventory_minimizes_secrets_tracks_nested_disks_and_merges(variables):
    variables.update(aws_region="us-east-1", lab_name="winlab")
    source = state(
        row(
            "aws_instance",
            "i-test",
            root_block_device=[{"volume_id": "vol-root"}],
            ebs_block_device=[{"volume_id": "vol-extra"}],
            primary_network_interface_id="eni-test",
            password="PRIVATE",
        ),
        row("aws_ssm_parameter", "parameter-id", name="/range-lab/test", value="PRIVATE"),
        row("random_password", "password-id", result="PRIVATE"),
    )
    result = cleanup.capture_inventory(source, variables, ACCOUNT)
    assert {r["id"] for r in result["resources"]} == {
        "i-test",
        "vol-root",
        "vol-extra",
        "eni-test",
        "/range-lab/test",
    }
    assert "PRIVATE" not in json.dumps(result)
    assert variables["windows_admin_password"] not in json.dumps(result)
    assert cleanup.capture_inventory(EMPTY, variables, ACCOUNT, result)["resources"] == result["resources"]
    with pytest.raises(ValueError, match="account/region"):
        cleanup.capture_inventory(EMPTY, variables, "999999999999", result)


@pytest.mark.parametrize(
    "code,expected",
    [
        ("InvalidVolume.NotFound", "absent"),
        ("UnauthorizedOperation", "unknown"),
        ("RequestLimitExceeded", "unknown"),
    ],
)
def test_sdk_missing_is_absent_but_denial_or_throttling_is_unknown(code, expected):
    sdk = boto3.Session(
        region_name="us-east-1", aws_access_key_id="fake", aws_secret_access_key="fake"
    ).client("ec2")
    with Stubber(sdk) as stub:
        stub.add_client_error(
            "describe_volumes",
            service_error_code=code,
            expected_params={"VolumeIds": ["vol-0123456789abcdef0"]},
        )
        result = cleanup.check_resource(
            SimpleNamespace(client=lambda _: sdk), inventory()["resources"][0], ACCOUNT
        )
        assert result["status"] == expected
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "name,expected", [("terminated", "absent"), ("shutting-down", "remaining"), ("running", "remaining")]
)
def test_instance_state_must_be_terminated(name, expected):
    aws = FakeAWS(
        {
            "describe_instances": {
                "Reservations": [{"Instances": [{"InstanceId": "i-test", "State": {"Name": name}}]}]
            }
        }
    )
    assert (
        cleanup.check_resource(aws, {"kind": "aws_instance", "id": "i-test"}, ACCOUNT)["status"] == expected
    )


@pytest.mark.parametrize(
    "recycle,expected",
    [
        ({"Snapshots": [{"SnapshotId": "snap-test"}]}, "remaining"),
        ({"Snapshots": []}, "absent"),
        (ClientError({"Error": {"Code": "AccessDenied"}}, "list"), "unknown"),
    ],
)
def test_missing_snapshot_still_checks_recycle_bin(recycle, expected):
    aws = FakeAWS(
        {
            "describe_snapshots": ClientError({"Error": {"Code": "InvalidSnapshot.NotFound"}}, "describe"),
            "list_snapshots_in_recycle_bin": recycle,
        }
    )
    assert (
        cleanup.check_resource(aws, {"kind": "aws_ebs_snapshot", "id": "snap-test"}, ACCOUNT)["status"]
        == expected
    )


def test_bucket_inventory_paginates_and_matches_exact_name():
    def buckets(args):
        assert args["Prefix"] == "lab-bucket"
        return (
            {"Buckets": [{"Name": "lab-bucket"}]}
            if args.get("ContinuationToken")
            else {"Buckets": [{"Name": "lab-bucket-other"}], "ContinuationToken": "next"}
        )

    aws = FakeAWS({"list_buckets": buckets})
    assert (
        cleanup.check_resource(aws, {"kind": "aws_s3_bucket", "id": "lab-bucket"}, ACCOUNT)["status"]
        == "remaining"
    )
    assert len(aws.calls) == 2
    aws.responses["list_buckets"] = ClientError({"Error": {"Code": "AccessDenied"}}, "list")
    assert (
        cleanup.check_resource(aws, {"kind": "aws_s3_bucket", "id": "lab-bucket"}, ACCOUNT)["status"]
        == "unknown"
    )


def test_discovery_captures_untagged_attachments_recycled_data_and_excludes_source_image():
    inv = inventory()
    inv["retained"] = [{"kind": "Source BYOL AMI", "id": "ami-source"}]
    inv["resources"].append({"kind": "aws_instance", "id": "i-untagged"})
    aws = FakeAWS(
        {
            "describe_instances": lambda p: (
                {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-untagged",
                                    "BlockDeviceMappings": [{"Ebs": {"VolumeId": "vol-untagged"}}],
                                    "NetworkInterfaces": [{"NetworkInterfaceId": "eni-untagged"}],
                                }
                            ]
                        }
                    ]
                }
                if p.get("InstanceIds")
                else {"Reservations": []}
            ),
            "describe_images": {
                "Images": [
                    {"ImageId": "ami-source", "BlockDeviceMappings": [{"Ebs": {"SnapshotId": "snap-source"}}]}
                ]
            },
            "list_snapshots_in_recycle_bin": {
                "Snapshots": [
                    {"SnapshotId": "snap-recycled", "VolumeId": "vol-untagged"},
                    {"SnapshotId": "snap-unrelated", "VolumeId": "vol-other"},
                ]
            },
            "list_images_in_recycle_bin": {
                "Images": [{"ImageId": "ami-recycled", "Name": NAMESPACE + "-backup"}]
            },
        }
    )
    discovered, checks = cleanup.discover(aws, inv)
    ids = {r["id"] for r in discovered["resources"]}
    assert {"vol-untagged", "eni-untagged", "snap-recycled", "ami-recycled"} <= ids
    assert not {"ami-source", "snap-source", "snap-unrelated"} & ids
    assert "snap-source" in {r["id"] for r in discovered["retained"]}
    assert all(c["status"] == "checked" for c in checks)


@pytest.mark.parametrize(
    "problem",
    ["none", "disk", "permission", "capture_gap", "missing_inventory", "unsupported", "nonempty_state"],
)
def test_verification_never_confuses_empty_state_with_full_cleanup(problem):
    inv, tfstate, aws = inventory(), EMPTY, FakeAWS()
    if problem == "disk":
        aws.responses["describe_volumes"] = {"Volumes": [{"VolumeId": "vol-0123456789abcdef0"}]}
    if problem == "permission":
        aws.responses["list_buckets"] = ClientError({"Error": {"Code": "AccessDenied"}}, "list")
    if problem == "capture_gap":
        inv["pre_destroy_checks"][0]["status"] = "unknown"
    if problem == "missing_inventory":
        inv["captured"] = False
    if problem == "unsupported":
        inv["unsupported"] = ["aws_unknown.test"]
    if problem == "nonempty_state":
        tfstate = state(row("random_password", "secret-still-in-state"))
    _, report = cleanup.verify_cleanup(aws, inv, tfstate)
    assert report["verified"] is (problem == "none")
    assert report["local_artifacts"] != "removed"


def test_verification_rejects_wrong_account_or_region():
    aws = FakeAWS({"get_caller_identity": {"Account": "999999999999"}})
    with pytest.raises(ValueError, match="different AWS account/region"):
        cleanup.verify_cleanup(aws, inventory(), EMPTY)
    aws.responses = {}
    aws.region_name = "eu-west-1"
    with pytest.raises(ValueError):
        cleanup.verify_cleanup(aws, inventory(), EMPTY)


def test_purge_is_confined_and_rejects_symlinks(tmp_path):
    data = tmp_path / "data"
    base = data / "deployments" / ("a" * 32)
    base.mkdir(parents=True)
    (base / "state.backup").write_text("secret")
    other = data / "deployments" / ("b" * 32)
    other.mkdir()
    cleanup.purge_workspace(base, data)
    assert not base.exists() and other.exists()
    base.symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError):
        cleanup.purge_workspace(base, data)
    with pytest.raises(ValueError):
        cleanup.purge_workspace(tmp_path / ("a" * 32), data)
    base.unlink()
    other.rmdir()
    (data / "deployments").rmdir()
    (data / "deployments").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        cleanup.purge_workspace(base, data)


@pytest.mark.parametrize("remaining", [False, True])
def test_finish_cleanup_removes_secrets_only_after_verified_cloud_checks(
    client, deployment, connection, remaining
):
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True, exist_ok=True)
    (base / "terraform.tfstate.backup").write_text("PRIVATE")
    inv = inventory()
    with Session.begin() as s:
        s.add(Cleanup(deployment_id=deployment, inventory=inv))
        job = Job(deployment_id=deployment, operation="verify-cleanup", status="running")
        s.add(job)
        s.flush()
        job_id = job.id
    aws = FakeAWS(
        {"describe_volumes": {"Volumes": [{"VolumeId": inv["resources"][0]["id"]}]}} if remaining else {}
    )
    assert worker.finish_cleanup(deployment, job_id, aws, inv, EMPTY, base, attempts=1) is not remaining
    with Session.begin() as s:
        d, record = s.get(Deployment, deployment), s.get(Cleanup, deployment)
        assert bool(decrypt(d.variables)) is remaining
        assert record.purged is not remaining
        assert record.report["verified"] is not remaining
        assert s.get(Connection, connection).credentials
        saved = decrypt(s.get(RedeployConfiguration, deployment).variables)
        assert "windows_admin_password" not in saved
        assert saved["availability_zone"] == "us-east-1a"
        s.get(Job, job_id).status = "succeeded"
    assert base.exists() is remaining
    if not remaining:
        assert (
            client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).status_code == 409
        )
        assert (
            client.post(
                f"/api/deployments/{deployment}/jobs", json={"operation": "verify-cleanup"}
            ).status_code
            == 202
        )


@pytest.mark.parametrize("failure", [None, "capture", "apply", "release"])
def test_worker_saved_destroy_captures_before_apply_then_verifies(client, deployment, monkeypatch, failure):
    base = config.DATA / "deployments" / deployment
    lab = get_lab("windows-standalone-aws")
    shutil.copytree(config.CATALOG, base / "catalog", ignore=worker.ignore_catalog_files)
    shutil.copytree(base / "catalog", base / "work")
    root = base / "work" / lab["root_relative"]
    plan = root / "deployment.tfplan"
    plan.write_bytes(b"fixture destroy plan")
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status, d.plan = "destroy_planned", {"digest": digest, "operation": "destroy-plan"}
    job = client.post(
        f"/api/deployments/{deployment}/jobs", json={"operation": "destroy", "plan_digest": digest}
    ).json()["id"]
    worker.claim()
    aws = FakeAWS(
        {"list_buckets": ClientError({"Error": {"Code": "AccessDenied"}}, "list")}
        if failure == "capture"
        else {}
    )
    monkeypatch.setattr(worker, "aws_session", lambda *_: aws)
    calls = []

    def terraform(args, *rest, **kwargs):
        op = args[1]
        calls.append(op)
        if op == "show":
            return json.dumps(
                EMPTY
                if "apply" in calls
                else state(row("aws_ebs_volume", "vol-0123456789abcdef0"), row("aws_ec2_host", "h-owned"))
            )
        if op == "apply":
            with Session() as s:
                assert s.get(Cleanup, deployment).inventory["captured"]
            if failure == "apply":
                raise RuntimeError("Terraform deletion failed")
            if failure == "release":
                raise RuntimeError("releasing EC2 Host h-owned: ReleaseHosts AccessDenied")
        return ""

    monkeypatch.setattr(worker, "run_command", terraform)
    worker.execute(job)
    with Session() as s:
        record = s.get(Cleanup, deployment)
        assert record.report["verified"] is (failure is None)
        assert s.get(Job, job).status == ("succeeded" if failure is None else "failed")
        assert s.get(RunContext, job).phase == ("cleanup_verified" if failure is None else "cleanup_failed")
        assert record.purged is (failure is None)
    flow = client.get(f"/api/jobs/{job}/debug").json()["flow"]
    steps = {step["key"]: step for step in flow["steps"]}
    if failure:
        assert steps["inventory" if failure == "capture" else "destroy"]["status"] == "failed"
        assert steps["verify_cleanup"]["status"] == "not_run"
        assert steps["purge"]["status"] == "not_run"
    else:
        assert all(step["status"] == "completed" for step in flow["steps"])
        assert "Cleanup verified for the recorded scope" in flow["summary"]
    assert base.exists() is (failure is not None)
    assert ("apply" in calls) is (failure != "capture")
    if failure == "release":
        assert "ec2:ReleaseHosts" in client.get(f"/api/jobs/{job}/debug").json()["next_step"]
    if failure is None:
        # Recheck a purged lab uses saved scope/proof, not a recreated Terraform workspace.
        second = client.post(
            f"/api/deployments/{deployment}/jobs", json={"operation": "verify-cleanup"}
        ).json()["id"]
        worker.claim()
        before = copy.copy(calls)
        worker.execute(second)
        assert before == calls and not base.exists()
        with Session() as s:
            assert s.get(Job, second).status == "succeeded"


def test_verify_requires_inventory_and_destroy_requires_exact_operation(client, deployment):
    assert (
        client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "verify-cleanup"}).status_code
        == 409
    )
    with Session.begin() as s:
        d = s.get(Deployment, deployment)
        d.status, d.plan = "destroy_planned", {"digest": "fixture", "operation": "plan"}
    assert (
        client.post(
            f"/api/deployments/{deployment}/jobs", json={"operation": "destroy", "plan_digest": "fixture"}
        ).status_code
        == 409
    )


def test_missing_resource_identifier_and_missing_discovery_proof_cannot_verify(variables):
    variables.update(aws_region="us-east-1", lab_name="winlab")
    inv = cleanup.capture_inventory(state(row("aws_instance", None)), variables, ACCOUNT)
    _, report = cleanup.verify_cleanup(FakeAWS(), inv, EMPTY)
    assert not report["verified"]
    assert report["inventory_capture"][0]["status"] == "unknown"
    assert any(r["kind"] == "unsupported" for r in report["checks"])


def test_failed_local_purge_blocks_redeployment_and_can_resume(client, deployment, monkeypatch):
    inv = inventory()
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True, exist_ok=True)
    with Session.begin() as s:
        s.add(Cleanup(deployment_id=deployment, inventory=inv))
    original = worker.purge_workspace

    def interrupted_purge(*args):
        original(*args)  # Simulate failure after files were removed but before DB completion.
        raise OSError("fixture purge interruption")

    monkeypatch.setattr(worker, "purge_workspace", interrupted_purge)
    with pytest.raises(OSError):
        worker.finish_cleanup(deployment, "fixture-job", FakeAWS(), inv, EMPTY, base, attempts=1)
    assert not base.exists()
    with Session() as s:
        record = s.get(Cleanup, deployment)
        assert not record.report["verified"] and record.inventory["purge_started"]
        assert decrypt(s.get(Deployment, deployment).variables)
    assert client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).status_code == 409
    assert client.get(f"/api/deployments/{deployment}/redeploy-configuration").status_code == 409
    job = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "verify-cleanup"}).json()[
        "id"
    ]
    monkeypatch.setattr(worker, "purge_workspace", original)
    monkeypatch.setattr(worker, "aws_session", lambda *_: FakeAWS())
    monkeypatch.setattr(worker, "run_command", lambda *a, **kw: pytest.fail("Must not recreate purged state"))
    worker.claim()
    worker.execute(job)
    with Session() as s:
        assert s.get(Job, job).status == "succeeded"
        assert s.get(Cleanup, deployment).purged
        assert not decrypt(s.get(Deployment, deployment).variables)


@pytest.mark.parametrize(
    "host_state,expected",
    [
        ("available", "remaining"),
        ("pending", "remaining"),
        ("under-assessment", "remaining"),
        ("permanent-failure", "remaining"),
        ("released", "absent"),
        ("released-permanent-failure", "absent"),
    ],
)
def test_dedicated_host_requires_release(host_state, expected):
    sdk = boto3.Session(
        region_name="us-east-1", aws_access_key_id="fake", aws_secret_access_key="fake"
    ).client("ec2")
    with Stubber(sdk) as stub:
        stub.add_response(
            "describe_hosts",
            {"Hosts": [{"HostId": "h-0123456789abcdef0", "State": host_state}]},
            {"HostIds": ["h-0123456789abcdef0"]},
        )
        result = cleanup.check_resource(
            SimpleNamespace(client=lambda _: sdk),
            {"kind": "aws_ec2_host", "id": "h-0123456789abcdef0"},
            ACCOUNT,
        )
        assert result["status"] == expected
        assert result["aws_states"] == [{"host_id": "h-0123456789abcdef0", "state": host_state}]
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "code,status",
    [
        ("InvalidHostID.NotFound", "absent"),
        ("InvalidHostId.NotFound", "absent"),
        ("UnauthorizedOperation", "unknown"),
        ("InvalidHostId", "unknown"),
    ],
)
def test_dedicated_host_not_found_is_distinct_from_failed_read(code, status):
    aws = FakeAWS({"describe_hosts": ClientError({"Error": {"Code": code}}, "describe_hosts")})
    assert (
        cleanup.check_resource(aws, {"kind": "aws_ec2_host", "id": "h-fixture"}, ACCOUNT)["status"] == status
    )


def test_host_inventory_ownership_and_discovery_are_scoped(variables):
    variables.update(aws_region="us-east-1", lab_name="winlab")
    inv = cleanup.capture_inventory(
        state(row("aws_ec2_host", "h-owned"), row("aws_instance", "i-fixture", host_id="h-owned")),
        variables,
        ACCOUNT,
    )
    assert inv["dedicated_host_ownership"] == "deployment"
    assert not any(r["kind"] == "Dedicated Host" for r in inv["retained"])

    def hosts(args):
        assert "Filters" not in args
        if args.get("NextToken"):
            return {"Hosts": [{"HostId": "h-unrelated", "Tags": [{"Key": "Lab", "Value": "other-lab"}]}]}
        return {
            "Hosts": [{"HostId": "h-discovered", "Tags": [{"Key": "Lab", "Value": NAMESPACE}]}],
            "NextToken": "page2",
        }

    discovered, scans = cleanup.discover(FakeAWS({"describe_hosts": hosts}), inv)
    ids = {r["id"] for r in discovered["resources"] if r["kind"] == "aws_ec2_host"}
    assert ids == {"h-owned", "h-discovered"}
    assert all(r["status"] == "checked" for r in scans)
    legacy = cleanup.capture_inventory(
        state(row("aws_instance", "i-fixture", host_id="h-supplied")),
        {**variables, "dedicated_host_id": "h-supplied"},
        ACCOUNT,
    )
    assert legacy["dedicated_host_ownership"] == "external"
    assert any(r["id"] == "h-supplied" for r in legacy["retained"])
    # A lab tag accidentally applied to the supplied host must not transfer ownership.
    discovered, _ = cleanup.discover(
        FakeAWS(
            {
                "describe_hosts": {
                    "Hosts": [{"HostId": "h-supplied", "Tags": [{"Key": "Lab", "Value": NAMESPACE}]}]
                }
            }
        ),
        legacy,
    )
    assert "h-supplied" not in {r["id"] for r in discovered["resources"]}


def test_allocated_host_prevents_purge_even_with_empty_terraform_state(client, deployment):
    inv = inventory()
    inv["resources"] = [{"kind": "aws_ec2_host", "id": "h-still-allocated", "source": "fixture"}]
    base = config.DATA / "deployments" / deployment
    base.mkdir(parents=True, exist_ok=True)
    (base / "terraform.tfstate").write_text("recovery fixture")
    with Session.begin() as s:
        s.add(Cleanup(deployment_id=deployment, inventory=inv))
    aws = FakeAWS({"describe_hosts": {"Hosts": [{"HostId": "h-still-allocated", "State": "available"}]}})
    assert not worker.finish_cleanup(deployment, "fixture-job", aws, inv, EMPTY, base, attempts=1)
    assert (base / "terraform.tfstate").exists()
    with Session() as s:
        record = s.get(Cleanup, deployment)
        assert not record.purged and record.report["counts"]["remaining"] == 1
        assert decrypt(s.get(Deployment, deployment).variables)


def test_server_source_image_is_retained_from_partial_state(variables):
    variables.update(
        windows_profile="windows-server-2025", windows_ami_id="", aws_region="us-east-1", lab_name="winlab"
    )
    partial = state(row("aws_ec2_host", "h-owned"))
    partial["values"]["root_module"]["resources"] = [
        {
            "mode": "data",
            "type": "aws_ami",
            "address": "data.aws_ami.windows",
            "values": {"id": "ami-official-server"},
        }
    ]
    inv = cleanup.capture_inventory(partial, variables, ACCOUNT)
    assert inv["windows_profile"] == "windows-server-2025"
    assert any(r["id"] == "ami-official-server" and r["kind"] == "Source AWS AMI" for r in inv["retained"])
    assert "ami-official-server" not in {r["id"] for r in inv["resources"]}
