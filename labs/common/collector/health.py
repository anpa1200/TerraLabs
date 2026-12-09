import datetime
import json
import os
import subprocess
from pathlib import Path
from elastic_http import request
from kibana_dashboards import dashboard_status


def collect_status(settings, request=request):
    status = {
        "lab_id": settings["lab_id"],
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "configuring",
        "channels": {},
    }
    try:
        kibana = request("/api/status", port=443)
        status["kibana"] = kibana.get("status", {}).get("overall", {}).get("level", "unknown")
        status["dashboards"] = dashboard_status(
            request, settings["lab_id"], settings.get("telemetry_profile")
        )
        status["dashboards_ready"] = all(dashboard["available"] for dashboard in status["dashboards"])
        health = request("/_cluster/health")
        status["cluster"] = health["status"]
        for name, dataset in [
            ("security", "windows.security"),
            ("sysmon", "windows.sysmon"),
            ("defender", "windows.defender"),
        ]:
            result = request(
                "/logs-windows-*/_count",
                {
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {"event.dataset": dataset}},
                                {"term": {"lab.id.keyword": settings["lab_id"]}},
                            ]
                        }
                    }
                },
                "POST",
            )
            status["channels"][name] = result["count"] > 0
        heartbeat = request(
            "/logs-windows-*/_count",
            {
                "query": {
                    "bool": {
                        "filter": [
                            {"term": {"event.dataset": "range.health"}},
                            {"term": {"lab_health.lab_id": settings["lab_id"]}},
                            {"range": {"@timestamp": {"gte": "now-5m"}}},
                        ]
                    }
                }
            },
            "POST",
        )
        status["fresh_fluent_bit_heartbeat"] = heartbeat["count"] > 0
        if settings.get("telemetry_profile") == "domain":
            status["hosts"] = {}
            for role, host in settings.get("expected_hosts", {}).items():
                base = [
                    {"term": {"lab.id.keyword": settings["lab_id"]}},
                    {"term": {"host.name": host["name"]}},
                ]

                def count(filters):
                    return request(
                        "/logs-windows-*/_count", {"query": {"bool": {"filter": base + filters}}}, "POST"
                    )["count"]

                evidence = {}
                for source in ("security", "sysmon", "defender", "powershell_transcript", "firewall"):
                    evidence[source] = count([{"term": {"event.dataset": "windows." + source}}]) > 0
                for source in ("security", "sysmon", "operational"):
                    evidence["fresh_" + source] = (
                        count(
                            [
                                {"term": {"event.dataset": "windows." + source}},
                                {"range": {"@timestamp": {"gte": "now-5m", "lte": "now+1m"}}},
                            ]
                        )
                        > 0
                    )
                evidence["fresh_heartbeat"] = (
                    count(
                        [
                            {"term": {"event.dataset": "range.health"}},
                            {"range": {"@timestamp": {"gte": "now-5m", "lte": "now+1m"}}},
                        ]
                    )
                    > 0
                )
                normalization_failures = count(
                    [
                        {
                            "terms": {
                                "tags.keyword": [
                                    "windows_normalization_failed",
                                    "_xmlparsefailure",
                                    "_dateparsefailure",
                                    "unsupported_event_shape",
                                ]
                            }
                        },
                        {"range": {"event.ingested": {"gte": "now-5m"}}},
                    ]
                )
                evidence["normalization_ok"] = normalization_failures == 0
                if role == "dc":
                    for source in ("directory_service", "dns_server", "dns_debug"):
                        evidence[source] = count([{"term": {"event.dataset": "windows." + source}}]) > 0
                    evidence["account_creation"] = (
                        count(
                            [
                                {"term": {"event.dataset": "windows.security"}},
                                {"term": {"event.code": "4720"}},
                            ]
                        )
                        >= 44
                    )
                    evidence["directory_change"] = (
                        count(
                            [
                                {"term": {"event.dataset": "windows.security"}},
                                {"term": {"event.code": "5136"}},
                            ]
                        )
                        > 0
                    )
                status["hosts"][role] = {
                    "name": host["name"],
                    "evidence": evidence,
                    "recent_normalization_failures": normalization_failures,
                    "ready": all(evidence.values()),
                }
            status["hosts_ready"] = set(status["hosts"]) == {"dc", "windows"} and all(
                h["ready"] for h in status["hosts"].values()
            )
        status["status"] = (
            "ready"
            if all(status["channels"].values())
            and status["fresh_fluent_bit_heartbeat"]
            and health["status"] != "red"
            and status["kibana"] == "available"
            and status["dashboards_ready"]
            and status.get("hosts_ready", True)
            else "configuring"
        )
    except Exception as error:
        status["error"] = type(error).__name__
    return status


if __name__ == "__main__":
    settings = json.loads(Path("settings.json").read_text())
    status = collect_status(settings)
    Path("/tmp/range-collector-status.json").write_text(json.dumps(status))
    subprocess.run(
        [
            "aws",
            "s3",
            "cp",
            "/tmp/range-collector-status.json",
            f"s3://{settings['bucket']}/status/collector.json",
            "--only-show-errors",
        ],
        env={**os.environ, "AWS_DEFAULT_REGION": settings["region"]},
        check=True,
    )
