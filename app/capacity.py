"""AWS quota checks and explicit quota requests. This module never allocates hosts."""

import json
import re

from botocore.exceptions import BotoCoreError, ClientError

from app.cleanup import error_detail
from app.db import now

STANDARD = "Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances"
RELEASED = {"released", "released-permanent-failure"}
LIMITS = [
    "Checks cover regional Dedicated Host and collector On-Demand vCPU quotas, not every AWS service limit.",
    "Usage is a point-in-time estimate from hosts and instances; unused Capacity Reservations are not included. Other deployments can consume capacity before allocation.",
    "Account verification, AllocateHosts authorization and physical host capacity are only established by an actual allocation. Passing checks does not allocate or reserve a host.",
]


def pages(client, operation, collection, **kwargs):
    seen = set()
    while True:
        result = getattr(client, operation)(**kwargs)
        yield from result.get(collection, [])
        token = result.get("NextToken")
        if not token:
            return
        if token in seen:
            raise ValueError("AWS returned a repeated pagination token")
        seen.add(token)
        kwargs["NextToken"] = token


def quota_group(instance_type):
    family = instance_type.split(".")[0]
    prefix = re.match(r"[a-z]+", family)
    prefix = prefix.group() if prefix else ""
    names = {
        "dl": "DL",
        "f": "F",
        "g": "G and VT",
        "vt": "G and VT",
        "hpc": "HPC",
        "u": "High Memory",
        "inf": "Inf",
        "p": "P",
        "trn": "Trn",
        "x": "X",
    }
    if prefix in "a c d h i m r t z".split():
        return STANDARD
    return f"Running On-Demand {names[prefix]} instances" if prefix in names else None


def request_summary(request):
    return {
        key: (value.isoformat() if hasattr(value, "isoformat") else value)
        for key, value in request.items()
        if key in {"Id", "Status", "DesiredValue", "Created", "LastUpdated", "CaseId", "QuotaCode"}
    }


def request_history(client, code):
    history = [
        request_summary(r)
        for r in pages(
            client,
            "list_requested_service_quota_change_history_by_quota",
            "RequestedQuotas",
            ServiceCode="ec2",
            QuotaCode=code,
            MaxResults=100,
        )
    ]
    return sorted(history, key=lambda r: r.get("Created", ""), reverse=True)


def state_inventory(root):
    path = root / "terraform.tfstate"
    if not path.exists():
        return {
            "status": "absent",
            "resources": [],
            "observed_at": now().isoformat(),
            "source": "local Terraform state",
        }
    try:
        state = json.loads(path.read_text())
        if state.get("version") != 4 or not isinstance(state.get("resources"), list):
            raise ValueError("Unsupported state format")
        resources = []
        for r in state["resources"]:
            if r.get("mode") != "managed" or not r.get("type", "").startswith("aws_"):
                continue
            for instance in r.get("instances", []):
                values = instance.get("attributes", {})
                resources.append(
                    {
                        "type": r["type"],
                        "module": r.get("module", ""),
                        "name": r["name"],
                        "id": values.get("id"),
                        "state": values.get("instance_state") or values.get("state"),
                        "tainted": instance.get("status") == "tainted" or bool(instance.get("deposed")),
                    }
                )
        return {
            "status": "recorded",
            "resources": resources,
            "observed_at": now().isoformat(),
            "source": "local Terraform state",
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {
            "status": "unknown",
            "resources": [],
            "observed_at": now().isoformat(),
            "source": "local Terraform state",
            "error": "State could not be read safely; retain it for recovery.",
        }


def check_capacity(session, variables, account, existing=None, planned_changes=None):
    ec2, service = session.client("ec2"), session.client("service-quotas")
    region = variables["aws_region"]
    report = {
        "checked_at": now().isoformat(),
        "account": account,
        "region": region,
        "quotas": [],
        "limitations": LIMITS,
    }
    existing = (existing or {}).get("resources", [])
    own_hosts = {r["id"] for r in existing if r["type"] == "aws_ec2_host" and not r.get("tainted")}
    own_collectors = {
        r["id"]
        for r in existing
        if r["type"] == "aws_instance" and r["module"] == "module.collector" and not r.get("tainted")
    }
    for change in planned_changes or []:
        if change["action"] not in {"create", "replace"}:
            continue
        if change["address"] == "module.dedicated_host.aws_ec2_host.lab":
            own_hosts = set()
        if change["address"] == "module.collector.aws_instance.machine":
            own_collectors = set()
    try:
        quotas = list(pages(service, "list_service_quotas", "Quotas", ServiceCode="ec2", MaxResults=100))
        quota_error = None
    except (ClientError, BotoCoreError, ValueError) as error:
        quotas, quota_error = [], error_detail(error)

    def row(key, name, calculate):
        result = {
            "key": key,
            "name": name or "Unsupported collector instance family",
            "status": "unknown",
            "region": region,
        }
        report["quotas"].append(result)
        try:
            if quota_error:
                raise ValueError(quota_error)
            quota = next((q for q in quotas if q["QuotaName"] == name), None)
            if quota is None:
                raise ValueError("The applied quota could not be resolved for this exact instance family.")
            result.update(
                code=quota["QuotaCode"],
                limit=quota["Value"],
                adjustable=quota.get("Adjustable", False),
                console_url=f"https://console.aws.amazon.com/servicequotas/home?region={region}#!/services/ec2/quotas/{quota['QuotaCode']}",
            )
            used, additional, detail = calculate()
            required = used + additional
            result.update(
                used=used,
                additional=additional,
                required_total=required,
                detail=detail,
                status="passed" if additional == 0 or quota["Value"] >= required else "blocked",
            )
            try:
                result["requests"] = request_history(service, quota["QuotaCode"])
            except (ClientError, BotoCoreError, ValueError) as error:
                result["request_history_error"] = error_detail(error)
        except (ClientError, BotoCoreError, ValueError, KeyError) as error:
            result["error"] = error_detail(error)

    family = variables["windows_instance_type"].split(".")[0]

    def host_usage():
        hosts = []
        for h in pages(ec2, "describe_hosts", "Hosts", MaxResults=100):
            if h.get("OwnerId", account) != account or h["State"] in RELEASED:
                continue
            properties = h.get("HostProperties", {})
            host_family = properties.get("InstanceFamily") or properties.get("InstanceType", "").split(".")[0]
            if not host_family:
                raise ValueError("An allocated host's family is unknown; usage cannot be established.")
            if host_family == family:
                hosts.append(h)
        own = [h for h in hosts if h["HostId"] in own_hosts and h["State"] == "available"]
        additional = 0 if own or variables.get("dedicated_host_id") else 1
        return (
            len(hosts),
            additional,
            "Non-released hosts owned by this account in the selected family; includes hosts awaiting recovery/release. An available host already in this deployment's state is reused.",
        )

    domain = bool(variables.get("dc_instance_type"))
    if not domain:
        row("dedicated_hosts", f"Running Dedicated {family} Hosts", host_usage)
    else:
        report["limitations"] = [
            "Checks cover all three VMs in their regional On-Demand vCPU quota group; other service limits and physical EC2 capacity are not reserved.",
            LIMITS[1],
        ]

    group = quota_group(variables["collector_instance_type"])

    def instance_usage():
        desired = {"module.collector": variables["collector_instance_type"]}
        if domain:
            desired.update(
                {
                    'module.domain_windows["dc"]': variables["dc_instance_type"],
                    'module.domain_windows["windows"]': variables["windows_instance_type"],
                }
            )
            if any(quota_group(t) != group for t in desired.values()):
                raise ValueError(
                    "All domain lab instance types must share the Standard On-Demand quota group"
                )
        instances = [
            i
            for reservation in pages(
                ec2,
                "describe_instances",
                "Reservations",
                Filters=[{"Name": "instance-state-name", "Values": ["pending", "running", "stopping"]}],
            )
            for i in reservation["Instances"]
            if not i.get("InstanceLifecycle")
            and i.get("Placement", {}).get("Tenancy") != "host"
            and quota_group(i["InstanceType"]) == group
        ]
        types = sorted({*desired.values(), *[i["InstanceType"] for i in instances]})
        sizes = {}
        for offset in range(0, len(types), 100):
            for t in ec2.describe_instance_types(InstanceTypes=types[offset : offset + 100])["InstanceTypes"]:
                sizes[t["InstanceType"]] = t["VCpuInfo"]["DefaultVCpus"]
        used = sum(sizes[i["InstanceType"]] for i in instances)
        additional = (
            0
            if any(
                i["InstanceId"] in own_collectors and i["State"]["Name"] in {"pending", "running"}
                for i in instances
            )
            else sizes[variables["collector_instance_type"]]
        )
        if domain:
            additional = 0
            replaced = {c["address"] for c in planned_changes or [] if c["action"] in {"create", "replace"}}
            for module, instance_type in desired.items():
                owned = {
                    r["id"]
                    for r in existing
                    if r["type"] == "aws_instance" and r["module"] == module and not r.get("tainted")
                }
                if module + ".aws_instance.machine" in replaced:
                    owned.clear()
                if not any(
                    i["InstanceId"] in owned
                    and i["InstanceType"] == instance_type
                    and i["State"]["Name"] in {"pending", "running"}
                    for i in instances
                ):
                    additional += sizes[instance_type]
        return (
            used,
            additional,
            ("Lab requirement includes DC + member endpoint + ELK. " if domain else "")
            + "Default vCPUs for pending/running/stopping On-Demand instances in this quota group. Spot instances and Dedicated Host instances are excluded; stopping instances are counted conservatively.",
        )

    row("collector_vcpus", group, instance_usage)
    report["ready"] = all(q["status"] == "passed" for q in report["quotas"])
    return report


def request_increase(session, report, key, desired):
    quota = next((q for q in report["quotas"] if q["key"] == key), None)
    if not quota or quota["status"] == "unknown" or not quota.get("adjustable"):
        raise ValueError("Refresh AWS readiness and resolve quota read errors before submitting a request.")
    if (
        not isinstance(desired, int)
        or isinstance(desired, bool)
        or not 1 <= desired <= 100000
        or desired <= quota["limit"]
        or desired < quota["required_total"]
    ):
        raise ValueError(
            "The requested total must exceed the applied limit and cover current usage plus this lab."
        )
    service = session.client("service-quotas")
    for existing in request_history(service, quota["code"]):
        if existing["Status"] in {"PENDING", "CASE_OPENED"} or (
            existing["Status"] == "APPROVED" and existing["DesiredValue"] > quota["limit"]
        ):
            return {
                "submitted": False,
                "request": existing,
                "message": "An existing request is pending or awaiting quota propagation. Recheck its status; no duplicate request was submitted.",
            }
    result = service.request_service_quota_increase(
        ServiceCode="ec2", QuotaCode=quota["code"], DesiredValue=desired, SupportCaseAllowed=True
    )
    return {
        "submitted": True,
        "request": request_summary(result["RequestedQuota"]),
        "message": "Request submitted to AWS. AWS approval is separate from account validation and host allocation. Refresh readiness after approval.",
    }
