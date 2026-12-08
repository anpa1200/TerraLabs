"""Read-only AWS cleanup evidence. Terraform remains the only cloud deletion engine.

Only exact IDs and the deployment's unique namespace are examined. Permission
failures and unsupported resources are unknown, never evidence of deletion.
"""

import copy
import re
import shutil
from collections import Counter
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from app.db import now

# operation, ID argument, response collection, unambiguous missing-ID code
EC2 = {
    "aws_ec2_host": ("describe_hosts", "HostIds", "Hosts", "InvalidHostID.NotFound"),
    "aws_instance": ("describe_instances", "InstanceIds", "Reservations", "InvalidInstanceID.NotFound"),
    "aws_ebs_volume": ("describe_volumes", "VolumeIds", "Volumes", "InvalidVolume.NotFound"),
    "aws_network_interface": (
        "describe_network_interfaces",
        "NetworkInterfaceIds",
        "NetworkInterfaces",
        "InvalidNetworkInterfaceID.NotFound",
    ),
    "aws_vpc": ("describe_vpcs", "VpcIds", "Vpcs", "InvalidVpcID.NotFound"),
    "aws_subnet": ("describe_subnets", "SubnetIds", "Subnets", "InvalidSubnetID.NotFound"),
    "aws_security_group": ("describe_security_groups", "GroupIds", "SecurityGroups", "InvalidGroup.NotFound"),
    "aws_route_table": (
        "describe_route_tables",
        "RouteTableIds",
        "RouteTables",
        "InvalidRouteTableID.NotFound",
    ),
    "aws_internet_gateway": (
        "describe_internet_gateways",
        "InternetGatewayIds",
        "InternetGateways",
        "InvalidInternetGatewayID.NotFound",
    ),
    "aws_eip": ("describe_addresses", "AllocationIds", "Addresses", "InvalidAllocationID.NotFound"),
    "aws_ebs_snapshot": ("describe_snapshots", "SnapshotIds", "Snapshots", "InvalidSnapshot.NotFound"),
    "aws_ami": ("describe_images", "ImageIds", "Images", "InvalidAMIID.NotFound"),
}
PRIMARY = {*EC2, "aws_s3_bucket", "aws_ssm_parameter", "aws_iam_role", "aws_iam_instance_profile"}
PARENTS = {
    "aws_s3_object": ("aws_s3_bucket", "bucket"),
    "aws_s3_bucket_policy": ("aws_s3_bucket", "bucket"),
    "aws_s3_bucket_public_access_block": ("aws_s3_bucket", "bucket"),
    "aws_s3_bucket_server_side_encryption_configuration": ("aws_s3_bucket", "bucket"),
    "aws_route_table_association": ("aws_route_table", "route_table_id"),
    "aws_volume_attachment": ("aws_ebs_volume", "volume_id"),
    "aws_iam_role_policy": ("aws_iam_role", "role"),
}
LIMITS = [
    "Point-in-time AWS API evidence for recorded IDs and the lab namespace in the recorded account/region; not physical media sanitization.",
    "Deployment-owned Dedicated Hosts must be released. Source AWS/BYOL images and original snapshots, plus explicitly retained hosts from older deployments, remain.",
    "AWS Backup vaults, unlinked or cross-region/account copies, exported evidence, host/database backups and provider audit/billing records are outside this check.",
    "The shared AWS connection, application volumes, reusable non-sensitive configuration, redacted run history and non-secret cleanup inventory/report are retained.",
]


def resources(state):
    def walk(module):
        yield from module.get("resources", [])
        for child in module.get("child_modules", []):
            yield from walk(child)

    return [r for r in walk(state.get("values", {}).get("root_module", {})) if r.get("mode") == "managed"]


def add_resource(inventory, kind, identifier, source):
    if not identifier or not isinstance(identifier, str):
        return
    for row in inventory["resources"]:
        if row["kind"] == kind and row["id"] == identifier:
            return
    inventory["resources"].append({"kind": kind, "id": identifier, "source": source})


def capture_inventory(state, variables, account, previous=None):
    inventory = (
        copy.deepcopy(previous)
        if previous
        else {
            "version": 1,
            "resources": [],
            "unsupported": [],
            "namespace": None,
            "captured": False,
        }
    )
    region = variables["aws_region"]
    if inventory.get("account", account) != account or inventory.get("region", region) != region:
        raise ValueError("Cleanup inventory account/region does not match the deployment")
    inventory.update(account=account, region=region, captured_at=now().isoformat())
    inventory["windows_profile"] = variables.get("windows_profile", "windows11-byol")
    inventory["dedicated_host_ownership"] = "external" if variables.get("dedicated_host_id") else "deployment"
    backing_snapshots = [r for r in inventory.get("retained", []) if r["kind"] == "Source AMI snapshot"]
    image_kind = (
        "Source AWS AMI" if inventory["windows_profile"] == "windows-server-2025" else "Source BYOL AMI"
    )
    image_id = variables.get("windows_ami_id") or state.get("values", {}).get("outputs", {}).get(
        "windows_ami_id", {}
    ).get("value")
    if not image_id:
        image_id = next(
            (
                r.get("values", {}).get("id")
                for r in state.get("values", {}).get("root_module", {}).get("resources", [])
                if r.get("address") == "data.aws_ami.windows"
            ),
            None,
        )
    previous_images = [
        r for r in inventory.get("retained", []) if r["kind"] in {"Source AWS AMI", "Source BYOL AMI"}
    ]
    inventory["retained"] = [*previous_images, *backing_snapshots]
    if image_id and not any(r["id"] == image_id for r in inventory["retained"]):
        inventory["retained"].append(
            {
                "kind": image_kind,
                "id": image_id,
                "reason": "Source image and original backing snapshots; not created by this lab",
            }
        )
    if variables.get("dedicated_host_id"):
        inventory["retained"].append(
            {
                "kind": "Dedicated Host",
                "id": variables["dedicated_host_id"],
                "reason": "Supplied by you under the older configuration; may continue billing",
            }
        )
    namespaces = {inventory["namespace"]} if inventory.get("namespace") else set()
    for row in resources(state):
        kind, values = row["type"], row.get("values") or {}
        if kind == "random_id" and row.get("address") == "random_id.suffix" and values.get("hex"):
            namespaces.add(f"{variables['lab_name']}-{values['hex']}")
        if kind.startswith("random_"):
            continue  # Removed by Terraform and the local workspace purge.
        namespace = (values.get("tags_all") or values.get("tags") or {}).get("Lab")
        if namespace:
            namespaces.add(namespace)
        if kind in PRIMARY:
            identifier = (
                values.get("name")
                if kind in {"aws_ssm_parameter", "aws_iam_role", "aws_iam_instance_profile"}
                else values.get("id")
            )
            add_resource(inventory, kind, identifier, "Terraform state")
            if not identifier and row["address"] not in inventory["unsupported"]:
                inventory["unsupported"].append(row["address"])
        elif kind in PARENTS:
            parent, field = PARENTS[kind]
            add_resource(inventory, parent, values.get(field), "Parent covers dependent Terraform resource")
            if not values.get(field) and row["address"] not in inventory["unsupported"]:
                inventory["unsupported"].append(row["address"])
        else:
            if row["address"] not in inventory["unsupported"]:
                inventory["unsupported"].append(row["address"])
        if kind == "aws_instance":
            if not variables.get("dedicated_host_id"):
                add_resource(inventory, "aws_ec2_host", values.get("host_id"), "Instance placement")
            add_resource(
                inventory,
                "aws_network_interface",
                values.get("primary_network_interface_id"),
                "Instance interface",
            )
            for block in [*(values.get("root_block_device") or []), *(values.get("ebs_block_device") or [])]:
                add_resource(inventory, "aws_ebs_volume", block.get("volume_id"), "Instance block device")
    output_namespace = state.get("values", {}).get("outputs", {}).get("lab_id", {}).get("value")
    if output_namespace:
        namespaces.add(output_namespace)
    if len(namespaces) == 1 and re.fullmatch(r"[a-z][a-z0-9-]{2,19}-[0-9a-f]{8}", next(iter(namespaces))):
        inventory["namespace"] = next(iter(namespaces))
    elif namespaces:
        raise ValueError("Cleanup scope has an ambiguous or invalid lab namespace")
    inventory["captured"] = (
        bool(inventory["resources"])
        or bool(inventory.get("namespace") and resources(state))
        or inventory.get("captured", False)
    )
    return inventory


def pages(client, operation, collection, token="NextToken", **kwargs):
    """Explicit pagination also supports APIs without a boto paginator."""
    seen = set()
    while True:
        response = getattr(client, operation)(**kwargs)
        yield from response.get(collection, [])
        continuation = response.get(token)
        if not continuation:
            return
        if continuation in seen:
            raise ValueError("AWS returned a repeated pagination token")
        seen.add(continuation)
        kwargs[token] = continuation


def error_code(error):
    return (
        error.response.get("Error", {}).get("Code", "AWS error")
        if isinstance(error, ClientError)
        else type(error).__name__
    )


def error_detail(error):
    from app.security import Redactor

    message = f"{error_code(error)}: {error}"
    if isinstance(error, ClientError):
        metadata = error.response.get("ResponseMetadata", {})
        message += f"; operation={error.operation_name}; HTTP={metadata.get('HTTPStatusCode')}; request_id={metadata.get('RequestId')}; retries={metadata.get('RetryAttempts')}"
    return Redactor()(message)


def discover(session, inventory, progress=lambda _: None):
    """Read-only sweeps persist discoveries, including disks not separate TF resources."""
    inventory = copy.deepcopy(inventory)
    checks = []

    def scan(name, callback):
        progress(f"Cleanup discovery: {name}")
        try:
            count = callback()
            checks.append(
                {"check": name, "status": "checked", "detail": f"{count} matching records examined"}
            )
        except (ClientError, BotoCoreError, ValueError) as error:
            checks.append({"check": name, "status": "unknown", "detail": error_detail(error)})

    namespace = inventory.get("namespace")
    if not namespace:
        return inventory, [
            {
                "check": "Ownership namespace",
                "status": "unknown",
                "detail": "No pre-destruction lab namespace; full cleanup cannot be established",
            }
        ]
    ec2 = session.client("ec2")
    tag = [{"Name": "tag:Lab", "Values": [namespace]}]

    def source_snapshots():
        source_images = [
            r["id"]
            for r in inventory.get("retained", [])
            if r["kind"] in {"Source BYOL AMI", "Source AWS AMI"}
        ]
        if not source_images:
            return 0
        try:
            images = ec2.describe_images(
                ImageIds=source_images, IncludeDeprecated=True, IncludeDisabled=True
            ).get("Images", [])
        except ClientError as error:
            if error_code(error) == "InvalidAMIID.NotFound":
                return 0  # Preserve any backing IDs captured before deregistration.
            raise
        known = {r["id"] for r in inventory.get("retained", [])}
        for image in images:
            for block in image.get("BlockDeviceMappings", []):
                snapshot = block.get("Ebs", {}).get("SnapshotId")
                if snapshot and snapshot not in known:
                    inventory["retained"].append(
                        {
                            "kind": "Source AMI snapshot",
                            "id": snapshot,
                            "reason": "Backing snapshot of the supplied image",
                        }
                    )
                    known.add(snapshot)
        return len(images)

    scan("Supplied image backing snapshots (retained)", source_snapshots)

    def collect(operation, collection, kind, id_key, **kwargs):
        rows = list(pages(ec2, operation, collection, **kwargs))
        for row in rows:
            add_resource(inventory, kind, row[id_key], "AWS discovery")
            if kind == "aws_ami":
                for block in row.get("BlockDeviceMappings", []):
                    add_resource(
                        inventory,
                        "aws_ebs_snapshot",
                        block.get("Ebs", {}).get("SnapshotId"),
                        "Lab AMI backing snapshot",
                    )
        return len(rows)

    def instances():
        found = []
        for reservation in pages(ec2, "describe_instances", "Reservations", Filters=tag):
            found.extend(reservation.get("Instances", []))
        # Exact IDs still find instances whose tags were removed.
        known = [r["id"] for r in inventory["resources"] if r["kind"] == "aws_instance"]
        for identifier in known:
            try:
                result = ec2.describe_instances(InstanceIds=[identifier])
                for reservation in result.get("Reservations", []):
                    found.extend(reservation.get("Instances", []))
            except ClientError as error:
                if error_code(error) != "InvalidInstanceID.NotFound":
                    raise
        for instance in found:
            add_resource(inventory, "aws_instance", instance["InstanceId"], "AWS discovery")
            # Record replacement placement too; externally supplied hosts are filtered below.
            add_resource(
                inventory, "aws_ec2_host", instance.get("Placement", {}).get("HostId"), "Instance placement"
            )
            for block in instance.get("BlockDeviceMappings", []):
                add_resource(
                    inventory, "aws_ebs_volume", block.get("Ebs", {}).get("VolumeId"), "Attached disk"
                )
            for interface in instance.get("NetworkInterfaces", []):
                add_resource(
                    inventory,
                    "aws_network_interface",
                    interface.get("NetworkInterfaceId"),
                    "Attached interface",
                )
        return len(found)

    scan("Instances and attached disks/interfaces", instances)

    def hosts():
        # DescribeHosts documents fewer filters than the other EC2 describe APIs.
        # Paginate and match the exact ownership tag locally instead.
        found = 0
        for host in pages(ec2, "describe_hosts", "Hosts"):
            if any(t.get("Key") == "Lab" and t.get("Value") == namespace for t in host.get("Tags", [])):
                add_resource(inventory, "aws_ec2_host", host["HostId"], "Dedicated Host ownership tag")
                found += 1
        return found

    scan("Dedicated Hosts with the lab tag", hosts)
    for kind, operation, collection, key in [
        ("aws_ebs_volume", "describe_volumes", "Volumes", "VolumeId"),
        ("aws_vpc", "describe_vpcs", "Vpcs", "VpcId"),
        ("aws_subnet", "describe_subnets", "Subnets", "SubnetId"),
        ("aws_security_group", "describe_security_groups", "SecurityGroups", "GroupId"),
        ("aws_route_table", "describe_route_tables", "RouteTables", "RouteTableId"),
        ("aws_internet_gateway", "describe_internet_gateways", "InternetGateways", "InternetGatewayId"),
        ("aws_eip", "describe_addresses", "Addresses", "AllocationId"),
    ]:
        scan(
            f"Lab tag: {kind}",
            lambda op=operation, coll=collection, k=kind, key=key: collect(op, coll, k, key, Filters=tag),
        )
    for vpc in [r["id"] for r in inventory["resources"] if r["kind"] == "aws_vpc"]:
        scan(
            f"Interfaces in {vpc}",
            lambda v=vpc: collect(
                "describe_network_interfaces",
                "NetworkInterfaces",
                "aws_network_interface",
                "NetworkInterfaceId",
                Filters=[{"Name": "vpc-id", "Values": [v]}],
            ),
        )
    scan(
        "Snapshots with the lab tag",
        lambda: collect(
            "describe_snapshots",
            "Snapshots",
            "aws_ebs_snapshot",
            "SnapshotId",
            OwnerIds=["self"],
            Filters=tag,
        ),
    )
    for volume in [r["id"] for r in inventory["resources"] if r["kind"] == "aws_ebs_volume"]:
        scan(
            f"Snapshots of {volume}",
            lambda v=volume: collect(
                "describe_snapshots",
                "Snapshots",
                "aws_ebs_snapshot",
                "SnapshotId",
                OwnerIds=["self"],
                Filters=[{"Name": "volume-id", "Values": [v]}],
            ),
        )
    scan(
        "AMIs with the lab tag",
        lambda: collect(
            "describe_images",
            "Images",
            "aws_ami",
            "ImageId",
            Owners=["self"],
            IncludeDeprecated=True,
            IncludeDisabled=True,
            Filters=tag,
        ),
    )
    for snapshot in [r["id"] for r in inventory["resources"] if r["kind"] == "aws_ebs_snapshot"]:
        scan(
            f"AMIs referencing {snapshot}",
            lambda s=snapshot: collect(
                "describe_images",
                "Images",
                "aws_ami",
                "ImageId",
                Owners=["self"],
                IncludeDeprecated=True,
                IncludeDisabled=True,
                Filters=[{"Name": "block-device-mapping.snapshot-id", "Values": [s]}],
            ),
        )

    def recycled_snapshots():
        volumes = {r["id"] for r in inventory["resources"] if r["kind"] == "aws_ebs_volume"}
        snapshots = {r["id"] for r in inventory["resources"] if r["kind"] == "aws_ebs_snapshot"}
        found = 0
        for row in pages(ec2, "list_snapshots_in_recycle_bin", "Snapshots"):
            if row.get("VolumeId") in volumes or row["SnapshotId"] in snapshots:
                add_resource(inventory, "aws_ebs_snapshot", row["SnapshotId"], "AWS Recycle Bin: lab volume")
                found += 1
        return found

    def recycled_images():
        known = {r["id"] for r in inventory["resources"] if r["kind"] == "aws_ami"}
        found = 0
        for row in pages(ec2, "list_images_in_recycle_bin", "Images"):
            if row["ImageId"] in known or row.get("Name", "").startswith(namespace + "-"):
                add_resource(inventory, "aws_ami", row["ImageId"], "AWS Recycle Bin: lab image")
                found += 1
        return found

    scan("Recycle Bin snapshots linked to lab disks", recycled_snapshots)
    scan("Recycle Bin images linked to the lab", recycled_images)

    def buckets():
        result = list(
            pages(
                session.client("s3"),
                "list_buckets",
                "Buckets",
                token="ContinuationToken",
                Prefix=f"{namespace}-",
                MaxBuckets=1000,
            )
        )
        for item in result:
            add_resource(inventory, "aws_s3_bucket", item["Name"], "Deployment bucket prefix")
        return len(result)

    scan("Deployment S3 bucket prefix", buckets)

    def parameters():
        result = list(
            pages(
                session.client("ssm"),
                "describe_parameters",
                "Parameters",
                ParameterFilters=[
                    {"Key": "Name", "Option": "BeginsWith", "Values": [f"/range-lab/{namespace}/"]}
                ],
            )
        )
        for item in result:
            add_resource(inventory, "aws_ssm_parameter", item["Name"], "Deployment parameter prefix")
        return len(result)

    scan("Deployment SSM parameter prefix", parameters)

    def iam_names(operation, collection, field, kind):
        client = session.client("iam")
        matches = []
        for page in client.get_paginator(operation).paginate():
            matches.extend(
                item for item in page.get(collection, []) if item[field].startswith(namespace + "-")
            )
        for item in matches:
            add_resource(inventory, kind, item[field], "Deployment IAM name prefix")
        return len(matches)

    scan("Deployment IAM roles", lambda: iam_names("list_roles", "Roles", "RoleName", "aws_iam_role"))
    scan(
        "Deployment IAM instance profiles",
        lambda: iam_names(
            "list_instance_profiles", "InstanceProfiles", "InstanceProfileName", "aws_iam_instance_profile"
        ),
    )

    def tagged_resources():
        rows = list(
            pages(
                session.client("resourcegroupstaggingapi"),
                "get_resources",
                "ResourceTagMappingList",
                token="PaginationToken",
                TagFilters=[{"Key": "Lab", "Values": [namespace]}],
                ResourcesPerPage=100,
            )
        )
        for row in rows:
            arn = row["ResourceARN"]
            parts = arn.split(":", 5)
            resource = parts[-1]
            kind = (
                {
                    "instance": "aws_instance",
                    "dedicated-host": "aws_ec2_host",
                    "volume": "aws_ebs_volume",
                    "snapshot": "aws_ebs_snapshot",
                    "image": "aws_ami",
                    "vpc": "aws_vpc",
                    "subnet": "aws_subnet",
                    "security-group": "aws_security_group",
                    "route-table": "aws_route_table",
                    "internet-gateway": "aws_internet_gateway",
                    "network-interface": "aws_network_interface",
                    "elastic-ip": "aws_eip",
                }.get(resource.split("/")[0])
                if parts[2] == "ec2"
                else None
            )
            if kind:
                add_resource(inventory, kind, resource.split("/", 1)[1], "Lab tag sweep")
            elif parts[2] == "s3":
                add_resource(inventory, "aws_s3_bucket", resource, "Lab tag sweep")
            elif parts[2] == "ssm" and resource.startswith("parameter/"):
                add_resource(inventory, "aws_ssm_parameter", resource[len("parameter") :], "Lab tag sweep")
            elif parts[2] == "iam" and resource.startswith(("role/", "instance-profile/")):
                add_resource(
                    inventory,
                    "aws_iam_role" if resource.startswith("role/") else "aws_iam_instance_profile",
                    resource.rsplit("/", 1)[1],
                    "Lab tag sweep",
                )
            else:
                # Unknown tagged services must not silently disappear from evidence.
                add_resource(inventory, "unverified_tagged_resource", arn, "Lab tag sweep")
        return len(rows)

    scan("Other resources tagged with the lab namespace", tagged_resources)
    # Never classify the supplied host/image as lab-owned even if someone tagged it.
    retained = {item["id"] for item in inventory.get("retained", [])}
    inventory["resources"] = [r for r in inventory["resources"] if r["id"] not in retained]
    return inventory, checks


def check_resource(session, row, account):
    kind, identifier = row["kind"], row["id"]
    result = {**row, "status": "unknown", "detail": "Unsupported resource checker"}
    missing = set()
    try:
        if kind in EC2:
            operation, argument, collection, absent = EC2[kind]
            missing = {absent}
            if kind == "aws_ec2_host":
                missing.add("InvalidHostId.NotFound")
            client = session.client("ec2")
            kwargs = {argument: [identifier]}
            if kind == "aws_ami":
                kwargs.update(Owners=["self"], IncludeDeprecated=True, IncludeDisabled=True)
            items = getattr(client, operation)(**kwargs).get(collection, [])
            if kind == "aws_ec2_host":
                active = [
                    host
                    for host in items
                    if host.get("State") not in {"released", "released-permanent-failure"}
                ]
                return {
                    **result,
                    "status": "remaining" if active else "absent",
                    "aws_states": [
                        {"host_id": host.get("HostId"), "state": host.get("State", "unknown")}
                        for host in items
                    ],
                    "detail": "Dedicated Host remains allocated; release must complete before cleanup is verified"
                    if active
                    else "Dedicated Host released or absent",
                }
            if kind == "aws_instance":
                items = [
                    i
                    for r in items
                    for i in r.get("Instances", [])
                    if i.get("State", {}).get("Name") != "terminated"
                ]
            if kind in {"aws_ebs_snapshot", "aws_ami"} and not items:
                operation, argument, collection = (
                    ("list_snapshots_in_recycle_bin", "SnapshotIds", "Snapshots")
                    if kind == "aws_ebs_snapshot"
                    else ("list_images_in_recycle_bin", "ImageIds", "Images")
                )
                items = list(pages(client, operation, collection, **{argument: [identifier]}))
                if items:
                    return {**result, "status": "remaining", "detail": "Retained in AWS Recycle Bin"}
            return {
                **result,
                "status": "remaining" if items else "absent",
                "detail": "AWS resource still exists" if items else "Absent or EC2 instance terminated",
            }
        if kind == "aws_s3_bucket":
            # ListBuckets is account-scoped; HeadBucket 403/404 responses are ambiguous.
            items = list(
                pages(
                    session.client("s3"),
                    "list_buckets",
                    "Buckets",
                    token="ContinuationToken",
                    Prefix=identifier,
                    MaxBuckets=1000,
                )
            )
            exists = any(item["Name"] == identifier for item in items)
            return {
                **result,
                "status": "remaining" if exists else "absent",
                "detail": "Bucket still owned by account (contents may remain)"
                if exists
                else "Bucket absent from the authenticated account's bucket inventory",
            }
        if kind == "aws_ssm_parameter":
            items = list(
                pages(
                    session.client("ssm"),
                    "describe_parameters",
                    "Parameters",
                    ParameterFilters=[{"Key": "Name", "Option": "Equals", "Values": [identifier]}],
                )
            )
            return {
                **result,
                "status": "remaining" if items else "absent",
                "detail": "Parameter remains" if items else "Parameter absent",
            }
        if kind in {"aws_iam_role", "aws_iam_instance_profile"}:
            missing = {"NoSuchEntity", "NoSuchEntityException"}
            if kind == "aws_iam_role":
                session.client("iam").get_role(RoleName=identifier)
            else:
                session.client("iam").get_instance_profile(InstanceProfileName=identifier)
            return {**result, "status": "remaining", "detail": "IAM identity remains"}
    except (ClientError, BotoCoreError, ValueError) as error:
        code = error_code(error)
        if code in missing:
            # Deleted snapshots/images may still be recoverable; check the recycle bin.
            if kind in {"aws_ebs_snapshot", "aws_ami"}:
                try:
                    op, argument, collection = (
                        ("list_snapshots_in_recycle_bin", "SnapshotIds", "Snapshots")
                        if kind == "aws_ebs_snapshot"
                        else ("list_images_in_recycle_bin", "ImageIds", "Images")
                    )
                    retained = list(pages(session.client("ec2"), op, collection, **{argument: [identifier]}))
                    return {
                        **result,
                        "status": "remaining" if retained else "absent",
                        "detail": "Retained in AWS Recycle Bin"
                        if retained
                        else "Absent, including AWS Recycle Bin",
                    }
                except (ClientError, BotoCoreError, ValueError) as recycle_error:
                    return {**result, "detail": error_detail(recycle_error)}
            return {**result, "status": "absent", "detail": code}
        return {**result, "detail": error_detail(error)}
    return result


def verify_cleanup(session, inventory, state, progress=lambda _: None):
    report = {
        "checked_at": now().isoformat(),
        "scope": {
            "account": inventory.get("account"),
            "region": inventory.get("region"),
            "lab_namespace": inventory.get("namespace"),
        },
        "retained": inventory.get("retained", []),
        "limitations": LIMITS,
        "local_artifacts": "retained_pending_cloud_verification",
    }
    account = session.client("sts").get_caller_identity()["Account"]
    if account != inventory.get("account") or session.region_name != inventory.get("region"):
        raise ValueError("Refusing cleanup verification in a different AWS account/region")
    inventory, scans = discover(session, inventory, progress)
    report["retained"] = inventory.get("retained", [])
    report["scans"] = scans
    report["inventory_capture"] = inventory.get("pre_destroy_checks") or [
        {
            "check": "Pre-destruction discovery evidence",
            "status": "unknown",
            "detail": "No recorded discovery checks before deletion",
        }
    ]
    report["checks"] = []
    for row in inventory["resources"]:
        progress(f"Checking {row['kind']}: {row['id']}")
        report["checks"].append(check_resource(session, row, account))
    for address in inventory.get("unsupported", []):
        report["checks"].append(
            {
                "kind": "unsupported",
                "id": address,
                "status": "unknown",
                "detail": "Unsupported Terraform resource type or missing resource/parent identifier",
            }
        )
    remaining = resources(state)
    report["terraform_state"] = {
        "empty": not remaining,
        "remaining_addresses": [row["address"] for row in remaining],
        "evidence": "Saved empty-state verification before workspace purge"
        if inventory.get("purge_started")
        else "Current local Terraform state",
    }
    if not inventory.get("captured"):
        report["checks"].append(
            {
                "kind": "inventory",
                "id": "pre-destruction",
                "status": "unknown",
                "detail": "No recorded cloud resource inventory; absence cannot be proven",
            }
        )
    report["counts"] = dict(Counter(row["status"] for row in report["checks"]))
    report["verified"] = bool(
        inventory.get("captured")
        and inventory.get("namespace")
        and not remaining
        and all(row["status"] == "absent" for row in report["checks"])
        and all(row["status"] == "checked" for row in [*scans, *report["inventory_capture"]])
    )
    report["status"] = "cloud_verified" if report["verified"] else "incomplete"
    return inventory, report


def purge_workspace(base, data_root):
    """Unlink only this deployment tree. No claim of forensic disk sanitization."""
    base, parent = Path(base), Path(data_root) / "deployments"
    if (
        parent.is_symlink()
        or base.is_symlink()
        or not base.resolve().is_relative_to(Path(data_root).resolve())
        or base.parent.resolve() != parent.resolve()
        or not re.fullmatch(r"[0-9a-f]{32}", base.name)
    ):
        raise ValueError("Refusing to purge a path outside this deployment workspace")
    if base.exists():
        shutil.rmtree(base)
    if base.exists():
        raise RuntimeError("Deployment workspace remains after removal")
