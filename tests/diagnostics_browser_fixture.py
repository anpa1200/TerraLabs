"""Only synthetic history/local discard inside the no-worker browser fixture container."""

import sys

from sqlalchemy import select

from app import config, worker
from app.db import Cleanup, Deployment, Event, Job, Session, now

assert config.DATABASE_URL == "sqlite:////tmp/cleanup-preview.db"
deployment_id, phase = sys.argv[1:]
assert phase in {"failed", "discard"}
with Session.begin() as s:
    d = s.get(Deployment, deployment_id)
    assert d.name == "Diagnostics browser fixture"
    if phase == "failed":
        for job in s.scalars(select(Job).where(Job.deployment_id == d.id)):
            job.status = "failed"
        job = Job(deployment_id=d.id, operation="verify-cleanup", status="failed", finished_at=now())
        s.add(job)
        s.flush()
        s.add(
            Event(
                job_id=job.id,
                level="error",
                message="ValueError: Terraform state is missing; cleanup cannot be verified",
            )
        )
        s.add(
            Event(job_id=job.id, level="debug", message="Synthetic trace: worker.py:fixture; no cloud calls")
        )
        s.add(
            Cleanup(
                deployment_id=d.id,
                inventory={"captured": False, "resources": []},
                report={"verified": False, "error": "Terraform state is missing"},
            )
        )
        d.status = "verify_cleanup_failed"
    else:
        job = s.scalar(
            select(Job).where(Job.deployment_id == d.id, Job.operation == "discard", Job.status == "queued")
        )
        assert job
        job.status = "running"
        job_id = job.id
if phase == "discard":

    def forbidden(*args, **kwargs):
        raise AssertionError("Discard must not call AWS or Terraform")

    worker.aws_session = forbidden
    worker.run_command = forbidden
    worker.execute(job_id)
