"""Real TLS/auth/Logstash/Elasticsearch/Kibana test with SYNTHETIC event fixtures.

Runs only dedicated local test containers. Does not execute Windows or contact AWS.
"""

import base64
import datetime
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "labs/common/collector"))
from kibana_dashboards import definitions  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
work = Path(tempfile.mkdtemp(prefix="range-telemetry-test-"))
shutil.copytree(ROOT / "labs/common/collector", work, dirs_exist_ok=True)
password = "local-fixture-only-not-a-real-secret"
(work / ".env").write_text(
    "\n".join(
        f"{name}={password}"
        for name in [
            "ELASTIC_PASSWORD",
            "KIBANA_PASSWORD",
            "WRITER_PASSWORD",
            "INGEST_PASSWORD",
            "KIBANA_ENCRYPTION_KEY",
        ]
    )
    + "\n"
)
(work / "settings.json").write_text(
    json.dumps({"retention_days": 7, "lab_id": "integration-fixture", "telemetry_profile": "domain"})
)
(work / "certs").mkdir()
work.chmod(0o755)
for folder in ["es-data", "ls-data"]:
    (work / folder).mkdir(mode=0o777)
    (work / folder).chmod(0o777)
subprocess.run(
    [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(work / "certs/server.key"),
        "-out",
        str(work / "certs/server.crt"),
        "-days",
        "1",
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=DNS:localhost,DNS:elasticsearch,DNS:kibana,IP:127.0.0.1",
    ],
    check=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
shutil.copy(work / "certs/server.crt", work / "certs/ca.crt")
subprocess.run(
    [
        "openssl",
        "pkcs8",
        "-topk8",
        "-nocrypt",
        "-in",
        str(work / "certs/server.key"),
        "-out",
        str(work / "certs/server.pkcs8.key"),
    ],
    check=True,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
for file in (work / "certs").iterdir():
    file.chmod(0o644)
(work / "test.override.yaml").write_text("""services:
  elasticsearch:
    environment:
      ES_JAVA_OPTS: -Xms512m -Xmx512m
    mem_limit: 2g
    ports: !override ["127.0.0.1:19200:9200"]
    volumes:
      - ./es-data:/usr/share/elasticsearch/data
  kibana:
    ports: !override ["127.0.0.1:18443:5601"]
    mem_limit: 2g
  logstash:
    environment:
      LS_JAVA_OPTS: -Xms512m -Xmx512m
    mem_limit: 1536m
    ports: !override ["127.0.0.1:15044:5044"]
    volumes:
      - ./ls-data:/usr/share/logstash/data
""")
compose = [
    "docker",
    "compose",
    "-p",
    "range-telemetry-test",
    "-f",
    str(work / "compose.yaml"),
    "-f",
    str(work / "test.override.yaml"),
]
context = ssl.create_default_context(cafile=str(work / "certs/ca.crt"))


def request(port, path, body=None, user="elastic", secret=password, method=None):
    req = urllib.request.Request(
        f"https://localhost:{port}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode(),
            "Content-Type": "application/json",
            "kbn-xsrf": "test",
        },
        method=method,
    )
    with urllib.request.urlopen(req, context=context, timeout=10) as response:
        raw = response.read()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw.decode()


def wait_for(function, seconds=240):
    deadline = time.monotonic() + seconds
    last_error = None
    while True:
        try:
            result = function()
            if result:
                return result
        except urllib.error.HTTPError as error:
            if error.code not in (404, 429, 502, 503):
                raise RuntimeError(
                    f"Test request failed: HTTP {error.code}: {error.read()[:1000]!r}"
                ) from error
            last_error = error
        except OSError as error:
            last_error = error
        if time.monotonic() > deadline:
            raise TimeoutError(f"Service did not become ready; last transport error: {last_error}")
        time.sleep(3)


def fixture(provider, channel, code, record, data):
    from xml.sax.saxutils import escape

    date = datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    xml = f'<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><Provider Name="{provider}"/><EventID>{code}</EventID><TimeCreated SystemTime="{date}"/><EventRecordID>{record}</EventRecordID><Channel>{channel}</Channel><Computer>WIN11-FIXTURE</Computer></System><EventData>'
    xml += (
        "".join(f'<Data Name="{key}">{escape(value)}</Data>' for key, value in data.items())
        + "</EventData></Event>"
    )
    return {
        "System": xml,
        "Message": "Synthetic fixture; not captured Windows telemetry",
        "lab_id": "integration-fixture",
        "collected_at": date,
    }


try:
    subprocess.run(compose + ["up", "-d", "elasticsearch"], check=True)
    wait_for(lambda: request(19200, "/_cluster/health"))
    env = {**os.environ, "RANGE_ES_PORT": "19200", "RANGE_KIBANA_PORT": "18443"}
    subprocess.run(["python3", str(work / "configure-elastic.py")], cwd=work, env=env, check=True)
    subprocess.run(compose + ["up", "-d", "logstash", "kibana"], check=True)
    wait_for(lambda: request(18443, "/api/status"))
    subprocess.run(["python3", str(work / "configure-kibana.py")], cwd=work, env=env, check=True)
    # Exercise first boot before events exist, then a retry with an analyst edit.
    baseline = definitions("integration-fixture", "domain")
    identifier = next(iter(baseline))
    customized = request(18443, f"/api/dashboards/{identifier}")["data"]
    customized["title"] = "Analyst customization retained on retry"
    request(18443, f"/api/dashboards/{identifier}", customized, method="PUT")
    subprocess.run(["python3", str(work / "configure-kibana.py")], cwd=work, env=env, check=True)
    assert request(18443, f"/api/dashboards/{identifier}")["data"]["title"] == customized["title"]
    events = [
        fixture(
            "Microsoft-Windows-Sysmon",
            "Microsoft-Windows-Sysmon/Operational",
            1,
            100,
            {
                "Image": "C:\\Windows\\System32\\cmd.exe",
                "CommandLine": "cmd /c echo test",
                "ProcessId": "4321",
                "ParentProcessId": "1234",
                "ParentImage": "C:\\Windows\\explorer.exe",
                "User": "LAB\\analyst",
                "Hashes": "SHA256=" + "a" * 64,
            },
        ),
        fixture(
            "Microsoft-Windows-Security-Auditing",
            "Security",
            4625,
            101,
            {"SubjectUserName": "analyst", "SubjectDomainName": "LAB", "IpAddress": "192.0.2.10"},
        ),
        fixture(
            "Microsoft-Windows-Windows Defender",
            "Microsoft-Windows-Windows Defender/Operational",
            1000,
            102,
            {"Scan ID": "synthetic-scan"},
        ),
    ]
    domain_change = fixture(
        "Microsoft-Windows-Security-Auditing",
        "Security",
        5136,
        201,
        {
            "ObjectDN": "CN=user01,OU=Regular,OU=TerraLabs,DC=terralabs,DC=test",
            "AttributeLDAPDisplayName": "description",
            "SubjectUserName": "admin01",
            "SubjectDomainName": "TERRALABS",
        },
    )
    domain_change.update(host_name="DC01", host_role="domain-controller")
    dns = fixture("Microsoft-Windows-DNSServer", "Microsoft-Windows-DNSServer/Audit", 515, 202, {})
    dns.update(host_name="DC01", host_role="domain-controller")
    dns["System"] = dns["System"].replace(
        "<EventData></EventData>", "<UserData><Audit><Zone>terralabs.test</Zone></Audit></UserData>"
    )
    events += [domain_change, dns]
    # Real Windows providers emit empty and unnamed EventData as well as named fields.
    for record, payload in (
        (301, "<EventData/>"),
        (302, "<EventData><Data>classic positional value</Data></EventData>"),
        (303, "<EventData></EventData>"),
    ):
        classic = fixture("RangeLab", "Application", 1001, record, {})
        classic["System"] = classic["System"].replace("<EventData></EventData>", payload)
        events.append(classic)
    wait_for(lambda: request(15044, "/events", events, user="fluentbit"))
    request(15044, "/events", events, user="fluentbit")  # replay exercises deterministic document IDs
    request(
        15044,
        "/events",
        {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "lab_id": "integration-fixture",
            "status": "ready",
            "host": "WIN01",
        },
        user="fluentbit",
    )
    collected = datetime.datetime.now(datetime.timezone.utc).isoformat()
    files = [
        {
            "log_source": source,
            "log": "Synthetic raw line for " + source,
            "source_file": "fixture.log",
            "lab_id": "integration-fixture",
            "host_name": "DC01",
            "host_role": "domain-controller",
            "collected_at": collected,
        }
        for source in ("firewall", "powershell_transcript", "dns_debug")
    ]
    request(15044, "/events", files, user="fluentbit")
    stale = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=30)).isoformat()
    request(
        15044,
        "/events",
        {"timestamp": stale, "lab_id": "integration-fixture", "host": "STALE-FIXTURE", "status": "ready"},
        user="fluentbit",
    )
    try:
        request(15044, "/events", events, user="fluentbit", secret="wrong")
    except urllib.error.HTTPError as error:
        assert error.code == 401
    else:
        raise AssertionError("Ingestion accepted invalid credentials")

    def indexed():
        request(19200, "/logs-windows-*/_refresh", method="POST")
        hits = request(
            19200, "/logs-windows-*/_search", {"size": 20, "query": {"match_all": {}}}, method="POST"
        )["hits"]["hits"]
        return hits if len(hits) >= 13 else None

    hits = wait_for(indexed, 90)
    docs = [hit["_source"] for hit in hits]
    sysmon = next(d for d in docs if d.get("event", {}).get("dataset") == "windows.sysmon")
    security = next(d for d in docs if d.get("event", {}).get("dataset") == "windows.security")
    assert sysmon["process"]["pid"] == 4321
    assert sysmon["process"]["parent"]["pid"] == 1234
    assert sysmon["user"]["name"] == "analyst"
    assert sysmon["process"]["hash"]["sha256"] == "a" * 64
    assert security["event"]["outcome"] == "failure"
    assert security["source"]["ip"] == "192.0.2.10"
    assert len([d for d in docs if d.get("event", {}).get("dataset") == "windows.sysmon"]) == 1
    assert all(
        "windows_normalization_failed" not in d.get("tags", [])
        and "_xmlparsefailure" not in d.get("tags", [])
        for d in docs
    )
    change = next(d for d in docs if d.get("event", {}).get("code") == "5136")
    assert change["host"]["name"] == "DC01" and change["lab"]["role"] == "domain-controller"
    assert (
        change["directory"]["attribute"] == "description"
        and "CN=user01" in change["directory"]["object"]["dn"]
    )
    dns_doc = next(d for d in docs if d.get("event", {}).get("dataset") == "windows.dns_server")
    assert dns_doc["winlog"]["user_data"]["Audit"]["Zone"] == "terralabs.test"
    classic_docs = [d for d in docs if d.get("event", {}).get("code") == "1001"]
    assert len(classic_docs) == 3  # Retries must still deduplicate these event shapes.
    assert any(d["winlog"]["event_data"].get("param1") == "classic positional value" for d in classic_docs)
    for source in ("firewall", "powershell_transcript", "dns_debug"):
        raw = next(d for d in docs if d.get("event", {}).get("dataset") == "windows." + source)
        assert (
            raw["event"]["original"] == "Synthetic raw line for " + source and raw["host"]["name"] == "DC01"
        )
    stale_doc = next(d for d in docs if d.get("host", {}).get("name") == "STALE-FIXTURE")
    assert stale_doc["event"]["ingestion_delay_seconds"] >= 1790
    assert all("_dateparsefailure" not in d.get("tags", []) for d in docs)
    view = request(18443, "/api/data_views/data_view/range-windows")
    assert view["data_view"]["title"] == "logs-windows-*"
    dashboard_checks = []
    for identifier, definition in baseline.items():
        saved = request(18443, f"/api/dashboards/{identifier}")
        assert saved["data"]["query"] == definition["query"]
        assert len(saved["data"]["panels"]) == len(definition["panels"])
        predicates = [definition["query"]["expression"]]
        for panel in definition["panels"]:
            config = panel["config"]
            if "query" in config:
                predicates.append(config["query"]["expression"])
            for tab in config.get("tabs", []):
                predicates.append(tab["query"]["expression"])
            for layer in config.get("layers", []):
                for entry in layer.get("x", {}).get("filters", []):
                    predicates.append(entry["filter"]["expression"])
        result = request(
            19200,
            "/logs-windows-*/_search",
            {
                "size": 0,
                "aggs": {
                    str(i): {"filter": {"kql": {"query": expression}}}
                    for i, expression in enumerate(predicates)
                },
            },
            method="POST",
        )
        assert result["_shards"]["failed"] == 0
        dashboard_checks.append(
            {"id": identifier, "panels": len(definition["panels"]), "queries_validated": len(predicates)}
        )
    output = ROOT / "test-results"
    output.mkdir(exist_ok=True)
    (output / "telemetry-integration.json").write_text(
        json.dumps(
            {
                "result": "passed",
                "evidence": "synthetic fixtures through real TLS HTTP ingestion, Logstash, Elasticsearch and Kibana",
                "documents": docs,
                "dashboards": dashboard_checks,
                "dashboard_retry_preserves_customizations": True,
            },
            indent=2,
        )
    )
    print(
        "PASS: TLS ingestion, XML/ECS normalization, deduplication, health events, data view and retry-safe baseline dashboards with validated queries.",
        flush=True,
    )
finally:
    logs = subprocess.run(compose + ["logs", "--no-color", "--tail=100"], capture_output=True, text=True)
    output = ROOT / "test-results"
    output.mkdir(exist_ok=True)
    (output / "telemetry-containers.log").write_text(logs.stdout + logs.stderr)
    subprocess.run(compose + ["down", "--volumes"], check=False)
    print("Fixture artifacts:", work, flush=True)
