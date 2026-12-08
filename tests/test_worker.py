import datetime
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from app.db import Deployment, Job, Session
from app.worker import execute, verify_telemetry
from app import config
from app.security import Redactor
from app.worker import run_command


def test_runner_drains_buffer_and_preserves_json_capture(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr("app.worker.emit", lambda job, message, *args: events.append(message))
    payload = 'print(\'"secret"\\n{"@message":"done"}\\npartial\', end="")'
    run_command([sys.executable, "-c", payload], tmp_path, os.environ.copy(), "test", Redactor(["secret"]))
    assert '"[redacted]"' in events and "done" in events and "partial" in events
    result = run_command(
        [sys.executable, "-c", 'print("x" * 100000)'],
        tmp_path,
        os.environ.copy(),
        "test",
        Redactor([]),
        capture=True,
    )
    assert result == "x" * 100000 + "\n"


def test_runner_timeout_includes_unterminated_output(tmp_path, monkeypatch):
    monkeypatch.setattr("app.worker.emit", lambda *args: None)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        run_command(
            [sys.executable, "-c", 'import time; print("partial", end="", flush=True); time.sleep(20)'],
            tmp_path,
            os.environ.copy(),
            "test",
            Redactor([]),
            timeout=0.2,
        )
    assert time.monotonic() - start < 5


def test_failed_plan_preserves_workspace_and_removes_plaintext_inputs(client, deployment, monkeypatch):
    job = client.post(f"/api/deployments/{deployment}/jobs", json={"operation": "plan"}).json()["id"]
    from app.worker import claim

    claim()
    monkeypatch.setattr(
        "app.worker.aws_session",
        lambda *args: SimpleNamespace(
            client=lambda _: SimpleNamespace(get_caller_identity=lambda: {"Account": "123456789012"})
        ),
    )

    def fail(*args, **kwargs):
        assert args[2]["AWS_MAX_ATTEMPTS"] == "3"
        assert args[2]["AWS_RETRY_MODE"] == "standard"
        raise RuntimeError("intentional fixture failure")

    monkeypatch.setattr("app.worker.run_command", fail)
    monkeypatch.setattr("app.worker.assess_readiness", lambda *a, **kw: {"ready": True})
    execute(job)
    base = config.DATA / "deployments" / deployment
    assert (base / "catalog").exists()
    assert not list(base.rglob("deployment.auto.tfvars.json"))
    with Session() as s:
        assert s.get(Job, job).status == "failed"
        assert s.get(Deployment, deployment).status == "plan_failed"


def test_readiness_requires_all_families_and_fresh_reports(client, monkeypatch):
    monkeypatch.setattr("app.worker.emit", lambda *args: None)
    reports = {
        "windows": {"status": "ready"},
        "collector": {"status": "ready", "channels": {"security": True, "sysmon": True, "defender": False}},
    }

    def get_object(**kw):
        role = kw["Key"].split("/")[1].split(".")[0]
        return {
            "Body": SimpleNamespace(read=lambda _: json.dumps(reports[role]).encode()),
            "LastModified": datetime.datetime.now(datetime.timezone.utc),
        }

    session = SimpleNamespace(client=lambda _: SimpleNamespace(get_object=get_object))
    assert not verify_telemetry(session, {"artifact_bucket": "test"}, "job")["ready"]
    reports["collector"]["channels"]["defender"] = True
    assert verify_telemetry(session, {"artifact_bucket": "test"}, "job")["ready"]


@pytest.mark.parametrize(
    "problem",
    [
        None,
        "host_support",
        "architecture",
        "zone",
        "offering",
        "tpm",
        "collector_architecture",
        "collector_offering",
    ],
)
def test_managed_host_preflight_is_read_only_and_requires_compatible_capacity(variables, problem):
    from app.worker import preflight_aws

    variables.update(
        aws_region="us-east-1",
        windows_instance_type="m6i.large",
        collector_instance_type="m6i.xlarge",
        windows_disk_gb=100,
    )
    calls = []

    def describe_instance_types(**args):
        calls.append("describe_instance_types")
        if args["InstanceTypes"] == ["m6i.xlarge"]:
            return {
                "InstanceTypes": [
                    {
                        "MemoryInfo": {"SizeInMiB": 16384},
                        "VCpuInfo": {"DefaultVCpus": 4},
                        "ProcessorInfo": {
                            "SupportedArchitectures": [
                                "arm64" if problem == "collector_architecture" else "x86_64"
                            ]
                        },
                    }
                ]
            }
        return {
            "InstanceTypes": [
                {
                    "DedicatedHostsSupported": problem != "host_support",
                    "ProcessorInfo": {
                        "SupportedArchitectures": ["arm64" if problem == "architecture" else "x86_64"]
                    },
                    "SupportedBootModes": ["uefi"],
                    "NitroTpmSupport": "unsupported" if problem == "tpm" else "supported",
                }
            ]
        }

    # Any attempt to allocate a host or look up an existing host fails on this fake.
    ec2 = SimpleNamespace(
        describe_availability_zones=lambda **_: {
            "AvailabilityZones": [
                {
                    "RegionName": "eu-west-1" if problem == "zone" else "us-east-1",
                    "State": "available",
                    "ZoneType": "availability-zone",
                }
            ]
        },
        describe_instance_types=describe_instance_types,
        describe_instance_type_offerings=lambda **kw: {
            "InstanceTypeOfferings": []
            if problem == "offering"
            or (problem == "collector_offering" and kw["Filters"][1]["Values"] == ["m6i.xlarge"])
            else [{"InstanceType": kw["Filters"][1]["Values"][0]}]
        },
        describe_images=lambda **_: {
            "Images": [
                {
                    "Architecture": "x86_64",
                    "State": "available",
                    "BootMode": "uefi",
                    "TpmSupport": "v2.0",
                    "BlockDeviceMappings": [],
                }
            ]
        },
    )
    session = SimpleNamespace(client=lambda _: ec2)
    if problem:
        with pytest.raises(ValueError):
            preflight_aws(session, variables)
    else:
        preflight_aws(session, variables)
        assert calls == ["describe_instance_types", "describe_instance_types"]


@pytest.mark.parametrize("wrong_image", [False, True])
def test_server_preflight_resolves_official_parameter_without_client_tpm_requirement(variables, wrong_image):
    from app.worker import preflight_aws

    variables.update(
        windows_profile="windows-server-2025",
        windows_ami_id="",
        aws_region="us-east-1",
        windows_instance_type="m6i.large",
        collector_instance_type="m6i.xlarge",
        windows_disk_gb=100,
    )

    def parameter(**args):
        assert args == {"Name": "/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base"}
        return {"Parameter": {"Value": "ami-awsserver"}}

    def images(**args):
        assert args == {"ImageIds": ["ami-awsserver"], "Owners": ["amazon"]}
        return {
            "Images": [
                {
                    "Name": "Wrong-image" if wrong_image else "Windows_Server-2025-English-Full-Base-fixture",
                    "Platform": "windows",
                    "Architecture": "x86_64",
                    "State": "available",
                    "BootMode": "uefi",
                }
            ]
        }

    ec2 = SimpleNamespace(
        describe_availability_zones=lambda **_: {
            "AvailabilityZones": [
                {"RegionName": "us-east-1", "State": "available", "ZoneType": "availability-zone"}
            ]
        },
        describe_instance_types=lambda **_: {
            "InstanceTypes": [
                {
                    "DedicatedHostsSupported": True,
                    "ProcessorInfo": {"SupportedArchitectures": ["x86_64"]},
                    "SupportedBootModes": ["uefi"],
                    "MemoryInfo": {"SizeInMiB": 16384},
                    "VCpuInfo": {"DefaultVCpus": 4},
                }
            ]
        },
        describe_instance_type_offerings=lambda **_: {
            "InstanceTypeOfferings": [{"InstanceType": "m6i.large"}]
        },
        describe_images=images,
    )
    session = SimpleNamespace(
        client=lambda service: SimpleNamespace(get_parameter=parameter) if service == "ssm" else ec2
    )
    if wrong_image:
        with pytest.raises(ValueError, match="official AWS"):
            preflight_aws(session, variables)
    else:
        preflight_aws(session, variables)


def test_readiness_reports_bootstrap_failure_instead_of_waiting(client, monkeypatch):
    messages = []
    monkeypatch.setattr("app.worker.emit", lambda *args: messages.append(args))
    reports = {
        "windows": {"status": "failed", "error": "auditpol.exe /set exited with code 87"},
        "collector": {"status": "failed", "stage": "install-docker-compose", "exit_code": 1, "line": 51},
    }

    def get_object(**kw):
        role = kw["Key"].split("/")[1].split(".")[0]
        return {
            "Body": SimpleNamespace(read=lambda _: json.dumps(reports[role]).encode()),
            "LastModified": datetime.datetime.now(datetime.timezone.utc),
        }

    session = SimpleNamespace(client=lambda _: SimpleNamespace(get_object=get_object))
    assert not verify_telemetry(session, {"artifact_bucket": "test"}, "job")["ready"]
    assert messages[-1][2] == "error"
    assert "Windows startup failed: auditpol.exe /set exited with code 87" in messages[-1][1]
    assert "Collector startup failed: install-docker-compose (exit 1, line 51)" in messages[-1][1]
    assert "wait for initialization" not in messages[-1][1]
