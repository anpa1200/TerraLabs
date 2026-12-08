import base64
import json
import ssl
import os
import urllib.request
from pathlib import Path


def environment():
    return dict(line.split("=", 1) for line in Path(".env").read_text().splitlines() if "=" in line)


def request(path, body=None, method=None, port=9200):
    port = int(os.environ.get("RANGE_ES_PORT" if port == 9200 else "RANGE_KIBANA_PORT", port))
    env = environment()
    headers = {
        "Authorization": "Basic "
        + base64.b64encode(("elastic:" + env["ELASTIC_PASSWORD"]).encode()).decode(),
        "Content-Type": "application/json",
        "kbn-xsrf": "range-bootstrap",
    }
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"https://localhost:{port}{path}", data=data, headers=headers, method=method)
    context = ssl.create_default_context(cafile="certs/ca.crt")
    with urllib.request.urlopen(req, context=context, timeout=20) as response:
        content = response.read()
        return json.loads(content) if content else {}
