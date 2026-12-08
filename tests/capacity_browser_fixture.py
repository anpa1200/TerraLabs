"""Advance synthetic AWS workflow in the disposable preview, never the real database."""

import sys

from sqlalchemy import select

from app import config, worker
from app.db import Deployment, Event, Job, RunContext, Session, now
from tests.test_capacity import AWS

assert config.DATABASE_URL == "sqlite:////tmp/cleanup-preview.db"
deployment_id, phase = sys.argv[1:]
assert phase in {"blocked", "request", "approved", "ready", "plan", "allocating", "failed"}
aws = AWS(hosts=1 if phase == "ready" else 0)
with Session.begin() as s:
    d = s.get(Deployment, deployment_id)
    assert d.name == "AWS workflow browser fixture"
    for context in s.scalars(select(RunContext).where(RunContext.deployment_id == d.id)):
        request = context.report.get("quota_result", {}).get("request")
        if request:
            aws.history = [{**request, "Status": "APPROVED" if phase in {"approved", "ready"} else "PENDING"}]
    if phase in {"blocked", "approved", "ready"}:
        job = Job(deployment_id=d.id, operation="check-prerequisites", status="running")
        s.add(job)
        s.flush()
        job_id = job.id
    elif phase == "request":
        job = s.scalar(
            select(Job).where(
                Job.deployment_id == d.id, Job.operation == "request-quota", Job.status == "queued"
            )
        )
        assert job
        job.status, job_id = "running", job.id
    elif phase == "plan":
        d.status = "planned"
        d.plan = {
            "digest": "fixture-plan",
            "operation": "plan",
            "counts": {"create": 2, "update": 0, "delete": 0, "replace": 0},
            "changes": [
                {"address": "module.dedicated_host.aws_ec2_host.lab", "action": "create"},
                {"address": "module.network.aws_vpc.lab", "action": "create"},
            ],
        }
        job = Job(deployment_id=d.id, operation="plan", status="succeeded", finished_at=now())
        s.add(job)
        s.flush()
        s.add(RunContext(job_id=job.id, deployment_id=d.id, phase="plan_ready"))
    elif phase == "allocating":
        job = s.scalar(
            select(Job).where(Job.deployment_id == d.id, Job.operation == "apply", Job.status == "queued")
        )
        assert job
        job.status = "running"
        s.add(
            RunContext(job_id=job.id, deployment_id=d.id, phase="allocating_host", cloud_apply_started=True)
        )
    else:
        job = s.scalar(
            select(Job).where(Job.deployment_id == d.id, Job.operation == "apply", Job.status == "running")
        )
        assert job
        job.status, job.finished_at = "failed", now()
        context = s.get(RunContext, job.id)
        context.phase, context.updated_at = "failed", now()
        context.report = {
            "resources": {
                "status": "recorded",
                "source": "synthetic Terraform state",
                "observed_at": now().isoformat(),
                "resources": [{"type": "aws_ec2_host", "id": "h-browser-fixture", "state": "available"}],
            }
        }
        d.status, d.plan = "apply_failed", {}
        s.add(
            Event(
                job_id=job.id,
                level="error",
                message="InsufficientInstanceCapacity: synthetic collector placement failure after host allocation",
            )
        )

if phase in {"blocked", "request", "approved", "ready"}:
    worker.aws_session = lambda *_: aws
    worker.preflight_aws = lambda *_: None

    def forbidden(*args, **kwargs):
        raise AssertionError("Readiness/quota workflow must not run Terraform")

    worker.run_command = forbidden
    worker.execute(job_id)
    assert len(aws.requests) == (1 if phase == "request" else 0)
    with Session() as s:
        assert s.get(Job, job_id).status == ("succeeded" if phase in {"request", "ready"} else "failed")
