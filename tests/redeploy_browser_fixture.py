"""Synthetic lifecycle states; refuse every database except the no-worker preview."""

import sys

from app import config
from app.db import Cleanup, Deployment, RedeployConfiguration, Session, now
from app.security import encrypt

assert config.DATABASE_URL == "sqlite:////tmp/cleanup-preview.db"
deployment_id, phase = sys.argv[1:]
assert phase in {"verified", "legacy", "incomplete"}
with Session.begin() as s:
    d = s.get(Deployment, deployment_id)
    assert d.name == "Redeploy browser fixture"
    record = s.get(Cleanup, deployment_id)
    if not record:
        record = Cleanup(deployment_id=deployment_id)
        s.add(record)
    verified = phase != "incomplete"
    d.status = "cleanup_verified" if verified else "cleanup_incomplete"
    record.purged = verified
    record.inventory = {"region": "us-east-1", "windows_profile": "windows-server-2025", "resources": []}
    record.report = {
        "verified": verified,
        "status": "verified" if verified else "incomplete",
        "local_artifacts": "removed" if verified else "retained_pending_cloud_verification",
        "checked_at": now().isoformat(),
    }
    if verified:
        d.variables, d.outputs, d.plan, d.readiness = encrypt({}), {}, {}, {}
    if phase == "legacy":
        record = s.get(RedeployConfiguration, deployment_id)
        if record:
            s.delete(record)
