"""Read account-enabled AWS regions and available standard Availability Zones."""

import boto3
from botocore.config import Config

from app.db import now
from app.placement_history import annotate_zones, host_capacity_history

ENABLED = {"opt-in-not-required", "opted-in"}
SDK_CONFIG = Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 1})


class AccountMismatch(ValueError):
    pass


def account_session(credentials, expected_account=None):
    session = boto3.Session(
        region_name="us-east-1",
        aws_access_key_id=credentials["access_key_id"],
        aws_secret_access_key=credentials["secret_access_key"],
        aws_session_token=credentials.get("session_token") or None,
    )
    account = session.client("sts", config=SDK_CONFIG).get_caller_identity()["Account"]
    if expected_account and account != expected_account:
        raise AccountMismatch("This connection is bound to another AWS account. Create a new connection.")
    return session, account


def discover_placement(
    credentials,
    expected_account=None,
    region=None,
    windows_instance_type=None,
    collector_instance_type=None,
    dc_instance_type=None,
):
    if bool(windows_instance_type) != bool(collector_instance_type):
        raise ValueError("Specify both Windows and ELK instance types for placement checks")
    session, account = account_session(credentials, expected_account)
    all_regions = session.client("ec2", config=SDK_CONFIG).describe_regions(AllRegions=True)["Regions"]
    regions = sorted(
        [
            {"name": r["RegionName"], "opt_in_status": r["OptInStatus"]}
            for r in all_regions
            if r.get("OptInStatus") in ENABLED
        ],
        key=lambda r: r["name"],
    )
    result = {
        "account": account,
        "checked_at": now().isoformat(),
        "regions": regions,
        "excluded_regions": len(all_regions) - len(regions),
        "region": region,
        "zones": [],
        "excluded_zones": 0,
    }
    if region is None:
        return result
    if region not in {r["name"] for r in regions}:
        raise ValueError("The selected region is not enabled for this AWS account. Refresh placement.")
    zones = session.client("ec2", region_name=region, config=SDK_CONFIG).describe_availability_zones(
        AllAvailabilityZones=False,
        Filters=[{"Name": "zone-type", "Values": ["availability-zone"]}],
    )["AvailabilityZones"]
    result["zones"] = sorted(
        [
            {"name": z["ZoneName"], "id": z["ZoneId"]}
            for z in zones
            if z.get("RegionName") == region
            and z.get("State") == "available"
            and z.get("ZoneType") == "availability-zone"
            and z.get("OptInStatus") in ENABLED
        ],
        key=lambda z: z["name"],
    )
    result["excluded_zones"] = len(zones) - len(result["zones"])
    if windows_instance_type:
        ec2 = session.client("ec2", region_name=region, config=SDK_CONFIG)
        requested = set([windows_instance_type, collector_instance_type])
        if dc_instance_type:
            requested.add(dc_instance_type)
        types = ec2.describe_instance_types(InstanceTypes=sorted(requested))["InstanceTypes"]
        host_supported = any(
            t.get("InstanceType") == windows_instance_type and t.get("DedicatedHostsSupported") for t in types
        )
        offerings, token, seen = {}, None, set()
        while True:
            response = ec2.describe_instance_type_offerings(
                LocationType="availability-zone",
                Filters=[{"Name": "instance-type", "Values": sorted(requested)}],
                **({"NextToken": token} if token else {}),
            )
            for offering in response.get("InstanceTypeOfferings", []):
                offerings.setdefault(offering["Location"], set()).add(offering["InstanceType"])
            token = response.get("NextToken")
            if not token:
                break
            if token in seen:
                raise ValueError("AWS returned a repeated instance offering pagination token")
            seen.add(token)
        for zone in result["zones"]:
            missing = sorted(requested - offerings.get(zone["name"], set()))
            zone.update(
                compatible=not missing and (host_supported or bool(dc_instance_type)),
                missing_instance_types=missing,
                dedicated_hosts_supported=host_supported,
            )
        result["instance_types"] = {"windows": windows_instance_type, "collector": collector_instance_type}
        if dc_instance_type:
            result["instance_types"]["dc"] = dc_instance_type
            result["checked_at"] = now().isoformat()
            return result
        history = host_capacity_history(
            session.client("cloudtrail", region_name=region, config=SDK_CONFIG),
            account,
            region,
            windows_instance_type,
        )
        if history.get("error"):
            from app.security import Redactor

            history["error"] = Redactor(list(credentials.values()))(history["error"])
        result["capacity_history"] = history
        annotate_zones(result["zones"], history)
    result["checked_at"] = now().isoformat()
    return result
