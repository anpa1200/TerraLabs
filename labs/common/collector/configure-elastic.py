import json
from pathlib import Path
from elastic_http import environment, request

env = environment()
settings = json.loads(Path("settings.json").read_text())
request("/_cluster/health")
request("/_security/user/kibana_system/_password", {"password": env["KIBANA_PASSWORD"]}, "POST")
request(
    "/_security/role/range_writer",
    {
        "cluster": ["monitor"],
        "indices": [
            {"names": ["logs-windows-*"], "privileges": ["write", "create_index", "view_index_metadata"]}
        ],
    },
    "PUT",
)
request(
    "/_security/user/range_writer", {"password": env["WRITER_PASSWORD"], "roles": ["range_writer"]}, "PUT"
)
request(
    "/_ilm/policy/range-retention",
    {
        "policy": {
            "phases": {
                "hot": {"actions": {}},
                "delete": {"min_age": str(settings["retention_days"]) + "d", "actions": {"delete": {}}},
            }
        }
    },
    "PUT",
)
request(
    "/_index_template/range-windows",
    {
        "index_patterns": ["logs-windows-*"],
        "priority": 250,
        "template": {
            "settings": {
                "number_of_shards": 1,
                "number_of_replicas": 0,
                "index.lifecycle.name": "range-retention",
            },
            "mappings": {
                "dynamic": True,
                "properties": {
                    "@timestamp": {"type": "date"},
                    "message": {"type": "match_only_text"},
                    "event": {
                        "properties": {
                            "code": {"type": "keyword"},
                            "dataset": {"type": "keyword"},
                            "ingested": {"type": "date"},
                            "ingestion_delay_seconds": {"type": "float"},
                            "original": {"type": "keyword", "index": False, "doc_values": False},
                        }
                    },
                    "winlog": {
                        "properties": {
                            "event_data": {"type": "flattened"},
                            "user_data": {"type": "flattened"},
                            "channel": {"type": "keyword"},
                            "provider_name": {"type": "keyword"},
                            "record_id": {"type": "keyword"},
                        }
                    },
                    "host": {"properties": {"name": {"type": "keyword"}, "ip": {"type": "ip"}}},
                    "source": {"properties": {"ip": {"type": "ip"}, "port": {"type": "long"}}},
                    "destination": {"properties": {"ip": {"type": "ip"}, "port": {"type": "long"}}},
                    "process": {
                        "properties": {
                            "pid": {"type": "long"},
                            "command_line": {"type": "wildcard"},
                            "executable": {"type": "keyword"},
                            "parent": {
                                "properties": {"pid": {"type": "long"}, "command_line": {"type": "wildcard"}}
                            },
                        }
                    },
                    "lab_health": {"type": "flattened"},
                    "lab": {
                        "properties": {
                            "id": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                            "role": {"type": "keyword"},
                        }
                    },
                    "directory": {
                        "properties": {
                            "object": {"properties": {"dn": {"type": "keyword"}}},
                            "attribute": {"type": "keyword"},
                        }
                    },
                },
            },
        },
    },
    "PUT",
)
print("Elasticsearch users, mappings and retention configured.")
