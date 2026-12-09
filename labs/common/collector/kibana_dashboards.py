"""Cloud-independent, lab-scoped baseline dashboards for Kibana 9.5+."""

import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import quote
import uuid

TEMPLATES = ("windows-security", "common-attack-behaviors")
DATA_VIEW_ID = "range-windows"


def dashboard_ids(lab_id, profile=None):
    if not isinstance(lab_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", lab_id):
        raise ValueError("A valid lab_id is required to scope Kibana dashboards")
    templates = TEMPLATES + (("active-directory", "domain-telemetry") if profile == "domain" else ())
    return {key: str(uuid.uuid5(uuid.NAMESPACE_URL, f"terralabs:{lab_id}:{key}")) for key in templates}


def _rison(value):
    if isinstance(value, str):
        return "'" + value.replace("!", "!!").replace("'", "!'") + "'"
    if isinstance(value, dict):
        return "(" + ",".join(k + ":" + _rison(v) for k, v in value.items()) + ")"
    if isinstance(value, list):
        return "!(" + ",".join(_rison(v) for v in value) + ")"
    if isinstance(value, bool):
        return "!t" if value else "!f"
    return str(value)


def discover_link(expression):
    state = {
        "dataSource": {"dataViewId": DATA_VIEW_ID, "type": "dataView"},
        "query": {"language": "kuery", "query": expression},
        "columns": ["event.dataset", "event.code", "process.command_line", "winlog.event_data"],
        "sort": [["@timestamp", "desc"]],
    }
    global_state = {
        "time": {"from": "now-24h", "to": "now"},
        "refreshInterval": {"pause": True, "value": 60000},
    }
    return (
        "/app/discover#/?_g=" + quote(_rison(global_state), safe="") + "&_a=" + quote(_rison(state), safe="")
    )


def definitions(lab_id, profile=None):
    identifiers = dashboard_ids(lab_id, profile)
    tokens = {
        "{{LAB_ID}}": lab_id,
        "{{SECURITY_DASHBOARD_ID}}": identifiers[TEMPLATES[0]],
        "{{ATTACK_DASHBOARD_ID}}": identifiers[TEMPLATES[1]],
    }

    def render(value):
        if isinstance(value, dict):
            return {key: render(item) for key, item in value.items()}
        if isinstance(value, list):
            return [render(item) for item in value]
        if isinstance(value, str):
            for token, replacement in tokens.items():
                value = value.replace(token, replacement)
        return value

    result = {}
    for key, identifier in identifiers.items():
        definition = render(json.loads((Path(__file__).parent / "dashboards" / f"{key}.json").read_text()))
        if key == "common-attack-behaviors":
            buckets = next(
                panel["config"]["layers"][0]["x"]["filters"]
                for panel in definition["panels"]
                if panel["config"].get("title") == "Observed events by behavior"
            )
            links = "## Investigate in Discover\n" + "\n".join(
                f"- [{item['label']}]({discover_link(item['filter']['expression'])})" for item in buckets
            )
            for panel in definition["panels"]:
                if panel["config"].get("content") == "{{SCENARIO_LINKS}}":
                    panel["config"]["content"] = links
        result[identifier] = definition
    return result


def _get_dashboard(request, identifier):
    try:
        result = request(f"/api/dashboards/{identifier}", port=443)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    if result.get("id") != identifier or not isinstance(result.get("data"), dict):
        raise ValueError("Kibana returned an invalid dashboard readback")
    return result["data"]


def ensure_dashboards(request, lab_id, profile=None):
    """Create missing baselines; retries never replace an existing user's edits."""
    reports = []
    for identifier, definition in definitions(lab_id, profile).items():
        existing = _get_dashboard(request, identifier)
        created = existing is None
        if created:
            request(f"/api/dashboards/{identifier}", definition, "PUT", port=443)
            existing = _get_dashboard(request, identifier)
            if existing is None or existing.get("query") != definition["query"]:
                raise ValueError("Kibana dashboard creation could not be verified")
        reports.append(
            {
                "id": identifier,
                "title": existing.get("title", identifier),
                "path": f"/app/dashboards#/view/{identifier}",
                "created": created,
            }
        )
    return reports


def dashboard_status(request, lab_id, profile=None):
    reports = []
    for identifier in dashboard_ids(lab_id, profile).values():
        data = _get_dashboard(request, identifier)
        reports.append(
            {
                "id": identifier,
                "title": data.get("title", identifier) if data else identifier,
                "path": f"/app/dashboards#/view/{identifier}",
                "available": data is not None,
            }
        )
    return reports
