"""Reuse configuration without reviving destroyed state or retaining guest secrets."""

from app.catalog import get_catalog
from app.db import RedeployConfiguration
from app.security import decrypt, encrypt


def reusable_values(lab, values):
    return {
        v["name"]: values[v["name"]] for v in lab["variables"] if not v["sensitive"] and v["name"] in values
    }


def remember_configuration(session, deployment, lab=None, snapshot=None, source_id=None):
    existing = session.get(RedeployConfiguration, deployment.id)
    if existing:
        return existing
    values = decrypt(deployment.variables)
    if not values:
        return None
    if lab is None:
        # Older deployments need their original declarations to classify secrets.
        # If that schema is unavailable, do not guess or obstruct destruction.
        try:
            lab = next(
                (
                    item
                    for item in get_catalog(snapshot if snapshot and snapshot.exists() else None)
                    if item["id"] == deployment.lab_id and item["revision"] == deployment.revision
                ),
                None,
            )
        except (OSError, ValueError):
            return None
        if lab is None:
            return None
    record = RedeployConfiguration(
        deployment_id=deployment.id,
        variables=encrypt(reusable_values(lab, values)),
        source_deployment_id=source_id,
    )
    session.add(record)
    return record


def can_redeploy(deployment, cleanup):
    if not cleanup or not cleanup.purged or cleanup.report.get("local_artifacts") != "removed":
        return False
    return (deployment.status == "cleanup_verified" and cleanup.report.get("verified") is True) or (
        deployment.status == "discarded" and cleanup.report.get("status") == "not_deployed"
    )


def configuration_for_redeploy(session, deployment, cleanup, lab):
    record = session.get(RedeployConfiguration, deployment.id)
    warnings = []
    if record:
        saved = decrypt(record.variables)
    else:
        # Pre-feature purges cannot be undone. Recover only explicit inventory facts.
        saved = {}
        inventory = cleanup.inventory
        if deployment.lab_id == "windows-standalone-aws":
            if inventory.get("region"):
                saved["aws_region"] = inventory["region"]
            if inventory.get("windows_profile"):
                saved["windows_profile"] = inventory["windows_profile"]
            image = next(
                (r.get("id") for r in inventory.get("retained", []) if r.get("kind") == "Source BYOL AMI"),
                None,
            )
            if image and saved.get("windows_profile", "windows11-byol") == "windows11-byol":
                saved["windows_ami_id"] = image
        warnings.append(
            "This lab was cleaned up before reusable settings were saved. Only available region/image "
            "details were recovered. Other fields use current defaults; review all settings and supply "
            "missing values. The old password and full configuration cannot be recovered."
        )
    values = reusable_values(lab, saved)
    omitted = sorted(set(saved) - set(values))
    if deployment.revision != lab["revision"]:
        warnings.append(
            "The catalog has changed since the original deployment. Your saved settings will be "
            "validated against the current configuration; the destroyed snapshot is not restored."
        )
    if omitted:
        warnings.append("Removed or now-sensitive settings were not copied: " + ", ".join(omitted))
    if cleanup.inventory.get("dedicated_host_ownership") == "external" or any(
        r.get("kind") == "Dedicated Host" for r in cleanup.inventory.get("retained", [])
    ):
        warnings.append(
            "The old deployment retained an externally supplied Dedicated Host. This configuration "
            "allocates a new host; the old host is not reused or released."
        )
    return {
        "source_deployment_id": deployment.id,
        "source_name": deployment.name,
        "source_revision": deployment.revision,
        "lab_id": deployment.lab_id,
        "connection_id": deployment.connection_id,
        "revision": lab["revision"],
        "configuration_saved": record is not None,
        "variables": values,
        "sensitive_fields": [v["name"] for v in lab["variables"] if v["sensitive"]],
        "warnings": warnings,
    }
