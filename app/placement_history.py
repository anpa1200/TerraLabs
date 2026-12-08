"""Advisory AWS allocation evidence, never a promise of present host capacity."""

import datetime as dt
import json
import re

from botocore.exceptions import BotoCoreError, ClientError

from app.db import now
from app.security import Redactor


def host_capacity_history(client, account, region, instance_type):
    checked = now()
    result = {
        "status": "checked",
        "checked_at": checked.isoformat(),
        "window_minutes": 60,
        "events": [],
        "truncated": False,
        "detail": "Recent allocation results are historical hints. They do not reserve or guarantee current capacity.",
    }
    try:
        response = client.lookup_events(
            LookupAttributes=[{"AttributeKey": "EventName", "AttributeValue": "AllocateHosts"}],
            StartTime=checked - dt.timedelta(hours=1),
            EndTime=checked,
            MaxResults=50,
        )
    except (BotoCoreError, ClientError) as error:
        result.update(
            status="unavailable",
            error=Redactor()(str(error)),
            detail="Recent host allocation history is unavailable. Check cloudtrail:LookupEvents permission or retry. Physical capacity remains unknown.",
        )
        return result
    result["truncated"] = bool(response.get("NextToken"))
    for row in response.get("Events", []):
        try:
            event = json.loads(row["CloudTrailEvent"])
            timestamp = row["EventTime"]
            if isinstance(timestamp, str):
                timestamp = dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=dt.timezone.utc)
            if not checked - dt.timedelta(hours=1) <= timestamp <= checked:
                continue
            if event.get("recipientAccountId") != account or event.get("awsRegion") != region:
                continue
            if event.get("eventName") != "AllocateHosts":
                continue
            params = event.get("requestParameters") or {}
            message = event.get("errorMessage", "")
            error = event.get("errorCode", "")
            zone, target = params.get("availabilityZone"), params.get("instanceType")
            # AWS can omit failed requestParameters. Extract only the explicit type/zone
            # pair from its capacity error, never assume an unrelated account event applies.
            match = re.search(
                r"sufficient ([a-z0-9.-]+) capacity in the Availability Zone you requested \(([a-z0-9-]+)\)",
                message,
            )
            if match:
                target, zone = match.groups()
            if target != instance_type or not zone or not re.fullmatch(re.escape(region) + r"[a-z]", zone):
                continue
            if error and "InsufficientHostCapacity" not in error:
                continue
            suggested = []
            if error:
                alternatives = re.search(r"by specifying (.+?) in your request", message)
                if alternatives:
                    suggested = sorted(
                        set(re.findall(r"\b" + re.escape(region) + r"[a-z]\b", alternatives[1]))
                    )
            result["events"].append(
                {
                    "zone": zone,
                    "status": "recent_failure" if error else "recent_success",
                    "observed_at": timestamp.isoformat(),
                    "instance_type": instance_type,
                    "suggested_zones": suggested,
                    "request_id": event.get("requestID"),
                    "error_code": error or None,
                }
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # Unattributable records cannot establish a placement hint.
    result["events"].sort(key=lambda event: event["observed_at"], reverse=True)
    return result


def annotate_zones(zones, history):
    latest = {}
    for event in history["events"]:
        latest.setdefault(event["zone"], event)
    suggestions = {}
    for event in latest.values():
        if event["status"] == "recent_failure":
            for zone in event["suggested_zones"]:
                if zone not in suggestions or suggestions[zone]["observed_at"] < event["observed_at"]:
                    suggestions[zone] = event
    for zone in zones:
        direct, suggestion = latest.get(zone["name"]), suggestions.get(zone["name"])
        if direct and (not suggestion or direct["observed_at"] >= suggestion["observed_at"]):
            zone["capacity"] = {k: direct[k] for k in ("status", "observed_at", "request_id")}
        elif suggestion:
            zone["capacity"] = {
                "status": "aws_suggested",
                "observed_at": suggestion["observed_at"],
                "request_id": suggestion["request_id"],
            }
        else:
            zone["capacity"] = {"status": "unknown"}
    rank = {"aws_suggested": 0, "recent_success": 1, "unknown": 2, "recent_failure": 3}
    zones.sort(key=lambda z: (not z.get("compatible", True), rank[z["capacity"]["status"]], z["name"]))
