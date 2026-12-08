"""Only run inside the disposable no-worker cleanup preview container."""

import re
import sys

from sqlalchemy import select

from app import config
from app.db import Cleanup, Deployment, Job, RunContext, Session, now
from app.security import encrypt

assert config.DATABASE_URL == "sqlite:////tmp/cleanup-preview.db", "Fixture refused non-preview database"
deployment_id, phase = sys.argv[1:]
assert re.fullmatch(r"[0-9a-f]{32}", deployment_id)
assert phase in {"deployed", "planned", "releasing", "incomplete", "verified"}

with Session.begin() as s:
    d = s.get(Deployment, deployment_id)
    assert d.name == "Cleanup browser fixture"
    for job in s.scalars(select(Job).where(Job.deployment_id == deployment_id)):
        job.status = "succeeded"
    record = s.get(Cleanup, deployment_id)
    if not record:
        record = Cleanup(deployment_id=deployment_id)
        s.add(record)
    retained = [
        {
            "kind": "Source BYOL AMI",
            "id": "ami-fixture-retained",
            "reason": "Supplied image and its original snapshots",
        }
    ]
    record.inventory = {
        "captured": True,
        "resources": [
            {"kind": "aws_ebs_volume", "id": "vol-fixture-leftover"},
            {"kind": "aws_ec2_host", "id": "h-fixture-owned"},
        ],
        "retained": retained,
        "pre_destroy_checks": [],
    }
    record.report = {}
    if phase == "deployed":
        d.status = "configuring"
        s.add(Job(deployment_id=deployment_id, operation="apply", status="succeeded"))
    elif phase == "planned":
        d.status = "destroy_planned"
        d.plan = {
            "operation": "destroy-plan",
            "digest": "browser-fixture-digest",
            "terraform_version": "fixture",
            "generated_at": now().isoformat(),
            "counts": {"delete": 3},
            "changes": [
                {"address": "aws_instance.fixture", "action": "delete"},
                {"address": "aws_ebs_volume.fixture", "action": "delete"},
                {"address": "module.dedicated_host.aws_ec2_host.lab", "action": "delete"},
            ],
        }
    elif phase == "releasing":
        job = s.scalar(
            select(Job)
            .where(Job.deployment_id == d.id, Job.operation == "destroy")
            .order_by(Job.created_at.desc())
        )
        assert job
        job.status = "running"
        s.add(RunContext(job_id=job.id, deployment_id=d.id, phase="releasing_host"))
    else:
        verified = phase == "verified"
        d.status, d.plan = ("cleanup_verified" if verified else "cleanup_incomplete"), {}
        record.report = {
            "verified": verified,
            "status": "verified" if verified else "incomplete",
            "checked_at": now().isoformat(),
            "scope": {"account": "123456789012", "region": "us-east-1", "lab_namespace": "winlab-a1b2c3d4"},
            "terraform_state": {"empty": True, "remaining_addresses": []},
            "counts": {"absent": 2 if verified else 0, "remaining": 0 if verified else 2},
            "checks": [
                {
                    "kind": "aws_ebs_volume",
                    "id": "vol-fixture-leftover",
                    "status": "absent" if verified else "remaining",
                    "detail": "Absent" if verified else "AWS resource still exists",
                },
                {
                    "kind": "aws_ec2_host",
                    "id": "h-fixture-owned",
                    "status": "absent" if verified else "remaining",
                    "detail": "Dedicated Host released or absent"
                    if verified
                    else "Dedicated Host remains allocated; release must complete before cleanup is verified",
                    "aws_states": [
                        {"host_id": "h-fixture-owned", "state": "released" if verified else "available"}
                    ],
                },
            ],
            "scans": [
                {
                    "check": "Snapshots with the lab tag",
                    "status": "checked" if verified else "unknown",
                    "detail": "0 matching records" if verified else "AccessDenied",
                }
            ],
            "inventory_capture": [],
            "retained": retained,
            "limitations": ["Fixture: scoped resource absence, not physical media sanitization."],
            "local_artifacts": "removed" if verified else "retained_pending_cloud_verification",
        }
        record.purged = verified
        if verified:
            d.variables, d.outputs, d.readiness = encrypt({}), {}, {}
