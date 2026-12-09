import json

import pytest

from app.catalog import catalog_revision, get_catalog, get_lab, read_variables, validate_variables
from app.security import Redactor


def test_hcl_inputs_are_read_from_any_tf_file(tmp_path):
    (tmp_path / "settings.tf").write_text(
        'variable "name" { type = string\n description = "Lab name" }\nvariable "enabled" { type = bool\n default = false }'
    )
    variables = read_variables(tmp_path)
    assert variables["name"]["required"]
    assert variables["name"]["type"] == "string"
    assert variables["enabled"]["default"] is False


def test_root_cannot_escape_catalog(tmp_path):
    directory = tmp_path / "bad"
    directory.mkdir()
    (directory / "lab.json").write_text(json.dumps({"id": "bad", "root": "../../"}))
    with pytest.raises(ValueError):
        get_catalog(tmp_path)


def test_guide_file_cannot_escape_configuration(tmp_path):
    lab = tmp_path / "example"
    (lab / "aws").mkdir(parents=True)
    (tmp_path / "private.json").write_text('{"schema_version":1}')
    (lab / "lab.json").write_text(json.dumps({"id": "example", "root": "aws", "guide": "../private.json"}))
    with pytest.raises(ValueError, match="inside its configuration"):
        get_catalog(tmp_path)


def test_guide_is_optional_and_versioned(tmp_path):
    lab = tmp_path / "example"
    (lab / "aws").mkdir(parents=True)
    manifest = {"id": "example", "root": "aws"}
    (lab / "lab.json").write_text(json.dumps(manifest))
    assert get_catalog(tmp_path)[0]["guide"] is None
    manifest["guide"] = "guide.json"
    (lab / "lab.json").write_text(json.dumps(manifest))
    (lab / "guide.json").write_text('{"schema_version":1,"overview":["A lab guide"]}')
    assert get_catalog(tmp_path)[0]["guide"]["overview"] == ["A lab guide"]
    (lab / "guide.json").write_text('{"schema_version":2}')
    with pytest.raises(ValueError, match="schema_version 1"):
        get_catalog(tmp_path)


def test_snapshot_hash_ignores_provider_cache(tmp_path):
    (tmp_path / "main.tf").write_text("")
    before = catalog_revision(tmp_path)
    (tmp_path / ".terraform").mkdir()
    (tmp_path / ".terraform/provider").write_bytes(b"cache")
    (tmp_path / "terraform.tfstate").write_text("private state")
    (tmp_path / "deployment.auto.tfvars.json").write_text("private inputs")
    assert catalog_revision(tmp_path) == before
    (tmp_path / "main.tf").write_text("# changed")
    assert catalog_revision(tmp_path) != before


def test_catalog_rejects_directory_symlink(tmp_path):
    (tmp_path / "alias").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlinks"):
        catalog_revision(tmp_path)


def test_missing_prerequisite_cannot_use_false_default():
    lab = {
        "variables": [
            {
                "name": "prepared",
                "type": "bool",
                "required": False,
                "default": False,
                "ui": {"must_be_true": True},
            }
        ]
    }
    with pytest.raises(ValueError, match="prerequisite"):
        validate_variables(lab, {})


def test_redactor_masks_values_and_obvious_secrets():
    redact = Redactor(["supersecret", "AKIA" + "A" * 16])
    text = redact("supersecret AKIA" + "A" * 16 + " password=other-secret")
    assert "supersecret" not in text and "other-secret" not in text


def test_typed_null_and_unknown_inputs():
    lab = {"variables": [{"name": "flag", "type": "bool", "required": True, "nullable": False}]}
    for value in [None, "true", 1]:
        with pytest.raises(ValueError):
            validate_variables(lab, {"flag": value})
    assert validate_variables(lab, {"flag": False}) == {"flag": False}


@pytest.mark.parametrize(
    "overrides",
    [
        {"windows_profile": "unknown"},
        {"windows_ami_id": ""},
        {"image_prepared": False},
        {"admin_allowed_cidr": "0.0.0.0/0"},
        {"admin_allowed_cidr": "::1/32"},
        {"admin_allowed_cidr": "999.1.1.1/32"},
        {"collector_disk_gb": "500"},
    ],
)
def test_profile_and_access_validation_rejects_invalid_inputs(variables, overrides):
    with pytest.raises(ValueError):
        validate_variables(get_lab("windows-standalone-aws"), {**variables, **overrides})


def test_hidden_byol_values_cannot_leak_into_server_deployment(variables):
    with pytest.raises(ValueError, match="not applicable"):
        validate_variables(
            get_lab("windows-standalone-aws"), {**variables, "windows_profile": "windows-server-2025"}
        )


def test_custom_capacity_values_remain_available(variables):
    values = validate_variables(
        get_lab("windows-standalone-aws"),
        {**variables, "windows_instance_type": "m6i.8xlarge", "collector_disk_gb": 750},
    )
    assert values["windows_instance_type"] == "m6i.8xlarge" and values["collector_disk_gb"] == 750
