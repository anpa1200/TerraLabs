"""Default dashboards must be scoped, retry-safe, and part of readiness."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest

COLLECTOR = Path(__file__).resolve().parents[1] / "labs/common/collector"
sys.path.insert(0, str(COLLECTOR))
from kibana_dashboards import dashboard_ids, dashboard_status, definitions, ensure_dashboards  # noqa: E402
from health import collect_status  # noqa: E402

spec = importlib.util.spec_from_file_location("configure_kibana", COLLECTOR / "configure-kibana.py")
configure_kibana = importlib.util.module_from_spec(spec)
spec.loader.exec_module(configure_kibana)


class Kibana:
    def __init__(self):
        self.dashboards = {}
        self.view = None
        self.writes = []
        self.failure = None

    def request(self, path, body=None, method=None, port=9200):
        if self.failure and self.failure[0] == path:
            raise HTTPError(path, self.failure[1], "fixture failure", {}, None)
        if path == "/api/status":
            return {"status": {"overall": {"level": "available"}}}
        if path == "/_cluster/health":
            return {"status": "green"}
        if path.endswith("/_count"):
            return {"count": 1}
        assert port == 443
        if path == "/api/data_views/default":
            return {}
        if path == "/api/data_views/data_view" and method == "POST":
            self.view = deepcopy(body["data_view"])
            return {"data_view": self.view}
        if path == "/api/data_views/data_view/range-windows":
            if self.view is None:
                raise HTTPError(path, 404, "missing", {}, None)
            return {"data_view": self.view}
        identifier = path.removeprefix("/api/dashboards/")
        if method == "PUT":
            self.dashboards[identifier] = deepcopy(body)
            self.writes.append(identifier)
        if identifier not in self.dashboards:
            raise HTTPError(path, 404, "missing", {}, None)
        return {"id": identifier, "data": deepcopy(self.dashboards[identifier])}


def test_baselines_are_per_lab_without_historical_results():
    a, b = definitions("lab-a"), definitions("lab-b")
    assert set(a).isdisjoint(b)
    assert set(a) == set(dashboard_ids("lab-a").values())
    for definition in a.values():
        serialized = json.dumps(definition)
        assert all(text not in serialized for text in ("Test_05", "TLAB2026", "2026-12-08", "{{"))
        assert definition["query"] == {"language": "kql", "expression": 'lab.id.keyword: "lab-a"'}
        assert definition["time_range"] == {"from": "now-24h", "to": "now"}
        assert definition["refresh_interval"] == {"pause": False, "value": 60000}


@pytest.mark.parametrize("lab_id", [None, "", 'bad" OR *', "x/y", "x\nother"])
def test_rejects_invalid_lab_scope(lab_id):
    with pytest.raises(ValueError, match="lab_id"):
        definitions(lab_id)


def test_bootstrap_retry_preserves_dashboard_and_data_view_edits():
    api = Kibana()
    created = configure_kibana.configure(api.request, "lab-a")
    assert len(created) == 2 and all(d["created"] for d in created)
    identifier = created[0]["id"]
    api.dashboards[identifier]["title"] = "Analyst customization"
    api.view["name"] = "Analyst view name"
    repeated = configure_kibana.configure(api.request, "lab-a")
    assert not any(d["created"] for d in repeated)
    assert api.dashboards[identifier]["title"] == "Analyst customization"
    assert api.view["name"] == "Analyst view name"
    assert len(api.writes) == 2


def test_partial_bootstrap_recovers_only_the_missing_dashboard():
    api = Kibana()
    first, second = dashboard_ids("lab-a").values()
    api.failure = (f"/api/dashboards/{second}", 503)
    with pytest.raises(HTTPError):
        ensure_dashboards(api.request, "lab-a")
    assert api.writes == [first]
    api.failure = None
    ensure_dashboards(api.request, "lab-a")
    assert api.writes == [first, second]


def test_authorization_failure_does_not_replace_a_dashboard():
    api = Kibana()
    identifier = next(iter(dashboard_ids("lab-a").values()))
    api.failure = (f"/api/dashboards/{identifier}", 403)
    with pytest.raises(HTTPError):
        ensure_dashboards(api.request, "lab-a")
    assert api.writes == []


def test_creation_requires_successful_readback():
    api = Kibana()

    def request(path, body=None, method=None, port=9200):
        if method == "PUT":
            return {}  # Simulate a write acknowledgement without persistence.
        return api.request(path, body, method, port)

    with pytest.raises(ValueError, match="could not be verified"):
        ensure_dashboards(request, "lab-a")


def test_readiness_requires_dashboards_as_well_as_telemetry():
    api = Kibana()
    missing = collect_status({"lab_id": "lab-a"}, request=api.request)
    assert missing["status"] == "configuring"
    assert not missing["dashboards_ready"]
    ensure_dashboards(api.request, "lab-a")
    ready = collect_status({"lab_id": "lab-a"}, request=api.request)
    assert ready["status"] == "ready" and ready["dashboards_ready"]
    assert len(ready["dashboards"]) == 2
    assert all(d["available"] for d in dashboard_status(api.request, "lab-a"))
