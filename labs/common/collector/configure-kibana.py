import json
from pathlib import Path
from urllib.error import HTTPError

from elastic_http import request
from kibana_dashboards import DATA_VIEW_ID, ensure_dashboards


def configure(request, lab_id, profile=None):
    request("/api/status", port=443)
    try:
        request(f"/api/data_views/data_view/{DATA_VIEW_ID}", port=443)
    except HTTPError as error:
        if error.code != 404:
            raise
        request(
            "/api/data_views/data_view",
            {
                "data_view": {
                    "id": DATA_VIEW_ID,
                    "title": "logs-windows-*",
                    "name": "TerraLabs · Windows telemetry",
                    "timeFieldName": "@timestamp",
                }
            },
            "POST",
            port=443,
        )
    request("/api/data_views/default", {"data_view_id": DATA_VIEW_ID, "force": False}, "POST", port=443)
    return ensure_dashboards(request, lab_id, profile)


if __name__ == "__main__":
    settings = json.loads(Path("settings.json").read_text())
    dashboards = configure(request, settings["lab_id"], settings.get("telemetry_profile"))
    print(f"Kibana data view and {len(dashboards)} baseline dashboards verified.")
