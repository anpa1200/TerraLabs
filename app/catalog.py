"""Only explicitly registered root modules are deployable. Never execute during discovery."""

import hashlib
import fnmatch
import json
import ipaddress
import re
from pathlib import Path

import hcl2

from app import config

EXCLUDED = {".terraform", ".git", "__pycache__"}
EXCLUDED_FILES = ("*.tfstate*", "*.tfvars*", "*.pyc")


def ignore_catalog_files(directory, names):
    return [
        name
        for name in names
        if name in EXCLUDED or any(fnmatch.fnmatch(name, pattern) for pattern in EXCLUDED_FILES)
    ]


def catalog_revision(directory=None):
    directory = Path(directory or config.CATALOG)
    digest = hashlib.sha256()
    for p in sorted(directory.rglob("*")):
        if any(x in EXCLUDED for x in p.parts) or ignore_catalog_files(None, [p.name]):
            continue
        if p.is_symlink():
            raise ValueError("Catalog symlinks are not supported")
        if p.is_file():
            digest.update(str(p.relative_to(directory)).encode())
            digest.update(p.read_bytes())
    return digest.hexdigest()


def read_variables(root):
    result = {}
    for path in sorted(root.glob("*.tf*")):
        if path.name.endswith(".tf.json"):
            raw = json.loads(path.read_text()).get("variable", {})
            entries = list(raw.items())
        elif path.suffix == ".tf":
            with path.open() as f:
                entries = [(k, v) for block in hcl2.load(f).get("variable", []) for k, v in block.items()]
        else:
            continue
        for name, declaration in entries:
            if name in result:
                raise ValueError(f"Duplicate variable: {name}")
            type_ = declaration.get("type", "any")
            if isinstance(type_, str) and type_.startswith("${"):
                type_ = type_[2:-1]
            result[name] = {
                "name": name,
                "type": type_,
                "description": declaration.get("description", ""),
                "required": "default" not in declaration,
                "sensitive": declaration.get("sensitive", False),
                "nullable": declaration.get("nullable", True),
                **(
                    {"default": declaration["default"]}
                    if "default" in declaration and not declaration.get("sensitive")
                    else {}
                ),
            }
    return result


def get_catalog(directory=None):
    directory = Path(directory or config.CATALOG).resolve()
    revision = catalog_revision(directory)
    result = []
    for manifest in sorted(directory.glob("*/lab.json")):
        meta = json.loads(manifest.read_text())
        root = (manifest.parent / meta["root"]).resolve()
        if not root.is_relative_to(directory) or not root.is_dir():
            raise ValueError("Lab root must be inside the catalog")
        variables = read_variables(root)
        guide = None
        if meta.get("guide"):
            guide_path = (manifest.parent / meta["guide"]).resolve()
            if not guide_path.is_relative_to(manifest.parent.resolve()) or not guide_path.is_file():
                raise ValueError("Lab guide must be a file inside its configuration directory")
            guide = json.loads(guide_path.read_text())
            if not isinstance(guide, dict) or guide.get("schema_version") != 1:
                raise ValueError("Lab guide must use schema_version 1")
        for name, details in meta.get("fields", {}).items():
            if name not in variables:
                raise ValueError(f"Unknown metadata field {name}")
            variables[name]["ui"] = details
        result.append(
            {
                **meta,
                "guide": guide,
                "variables": list(variables.values()),
                "revision": revision,
                "root_path": str(root),
                "root_relative": str(root.relative_to(directory)),
            }
        )
    return result


def get_lab(lab_id):
    for lab in get_catalog():
        if lab["id"] == lab_id:
            return lab
    raise ValueError("Configuration not found")


def validate_variables(lab, supplied):
    """Early shape validation. Terraform remains authoritative for HCL validation expressions."""
    declarations = {v["name"]: v for v in lab["variables"]}
    extra = set(supplied) - declarations.keys()
    if extra:
        raise ValueError("Unknown inputs: " + ", ".join(sorted(extra)))
    resolved = {name: v["default"] for name, v in declarations.items() if "default" in v}
    resolved.update(supplied)
    errors = []

    def matches(condition):
        return bool(condition) and all(resolved.get(key) == value for key, value in condition.items())

    for name, v in declarations.items():
        ui = v.get("ui", {})
        if ui.get("show_if") and not matches(ui["show_if"]):
            if name in supplied and supplied[name] != v.get("default"):
                errors.append(f"{name}: not applicable to the selected option")
            if "default" in v:
                resolved[name] = v["default"]
            else:
                resolved.pop(name, None)
            continue
        required = v["required"] or matches(ui.get("required_if"))
        value = resolved.get(name)
        if name not in resolved or (required and value in (None, "")):
            if required:
                errors.append(f"{name}: required")
            continue
        if value is None:
            if not v["nullable"]:
                errors.append(f"{name}: cannot be null")
        else:
            type_ = v["type"]
            valid = True
            if type_ == "string":
                valid = isinstance(value, str)
            elif type_ == "number":
                valid = type(value) in (int, float)
            elif type_ == "bool":
                valid = type(value) is bool
            elif isinstance(type_, str) and type_.startswith(("list(", "set(", "tuple(")):
                valid = isinstance(value, list)
            elif isinstance(type_, str) and type_.startswith(("map(", "object(")):
                valid = isinstance(value, dict)
            if not valid:
                errors.append(f"{name}: expected {type_}")
            policy = ui.get("password_requirements")
            if policy and isinstance(value, str):
                failed = []
                if not policy["min_length"] <= len(value) <= policy["max_length"]:
                    failed.append(f"{policy['min_length']}–{policy['max_length']} characters")
                failed.extend(
                    rule["label"] for rule in policy["rules"] if not re.search(rule["pattern"], value)
                )
                if failed:
                    errors.append(f"{ui.get('label', name)}: requires " + ", ".join(failed))
            if (ui.get("must_be_true") or matches(ui.get("must_be_true_if"))) and value is not True:
                errors.append(f"{name}: prerequisite must be met")
            if (
                ui.get("options")
                and not ui.get("allow_custom")
                and value not in [o["value"] for o in ui["options"]]
            ):
                errors.append(f"{name}: choose a listed option")
            if ui.get("auto_detect") == "public_ipv4":
                try:
                    network = ipaddress.ip_network(value)
                    if network.version != 4 or network.prefixlen != 32:
                        raise ValueError()
                except (ValueError, TypeError):
                    errors.append(f"{name}: enter one IPv4 address followed by /32")
        resolved[name] = value
    if errors:
        raise ValueError("; ".join(errors))
    return resolved
