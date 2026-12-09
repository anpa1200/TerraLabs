resource "random_id" "suffix" { byte_length = 4 }
resource "random_password" "secret" {
  for_each    = toset(["elastic", "kibana", "writer", "ingest", "forest_bootstrap", "dsrm"])
  length      = 40
  special     = false
  min_upper   = 2
  min_lower   = 2
  min_numeric = 2
}
locals {
  name   = "${var.lab_name}-${random_id.suffix.hex}"
  assets = "${path.module}/../../common"
  account_tiers = {
    regular      = [for i in range(1, 31) : format("user%02d", i)]
    privileged   = [for i in range(1, 11) : format("priv%02d", i)]
    admins       = [for i in range(1, 4) : format("admin%02d", i)]
    forest_admin = ["god-admin"]
  }
  hosts = {
    dc      = { hostname = "DC01", role = "domain-controller", instance_type = var.dc_instance_type, disk = var.dc_disk_gb, ip = module.network.dc_ip, sg = module.network.dc_security_group_id }
    windows = { hostname = "WIN01", role = "domain-member", instance_type = var.windows_instance_type, disk = var.windows_disk_gb, ip = module.network.endpoint_ip, sg = module.network.endpoint_security_group_id }
  }
  machine_secrets = {
    collector = jsonencode({ elastic_password = random_password.secret["elastic"].result, kibana_password = random_password.secret["kibana"].result, writer_password = random_password.secret["writer"].result, ingest_password = random_password.secret["ingest"].result })
    windows   = jsonencode({ admin_username = var.windows_admin_username, admin_password = var.windows_admin_password, ingest_password = random_password.secret["ingest"].result })
    dc        = jsonencode({ bootstrap_password = random_password.secret["forest_bootstrap"].result, dsrm_password = random_password.secret["dsrm"].result, ingest_password = random_password.secret["ingest"].result })
  }
}
resource "random_password" "account" {
  for_each    = toset(flatten(values(local.account_tiers)))
  length      = 32
  special     = false
  min_upper   = 2
  min_lower   = 2
  min_numeric = 2
}
module "network" {
  source            = "../../modules/aws/network"
  name              = local.name
  cidr              = var.vpc_cidr
  availability_zone = var.availability_zone
  admin_cidr        = var.admin_allowed_cidr
  enable_domain     = true
}
data "aws_ssm_parameter" "windows_server_ami" {
  name = "/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base"
}
data "aws_ami" "windows" {
  owners = ["amazon"]
  filter {
    name   = "image-id"
    values = [data.aws_ssm_parameter.windows_server_ami.value]
  }
  lifecycle {
    postcondition {
      condition     = startswith(self.name, "Windows_Server-2025-English-Full-Base-") && self.platform == "windows" && self.architecture == "x86_64"
      error_message = "Both Windows roles require the official AWS Server 2025 Full Base x86_64 image."
    }
  }
}
data "aws_ssm_parameter" "linux_ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}
resource "aws_s3_bucket" "artifacts" {
  bucket_prefix = "${local.name}-"
  force_destroy = true
}
resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "AES256" }
  }
}
resource "aws_s3_bucket_policy" "tls" {
  bucket = aws_s3_bucket.artifacts.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Deny", Principal = "*", Action = "s3:*", Resource = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"], Condition = { Bool = { "aws:SecureTransport" = "false" } } }] })
}
resource "aws_s3_object" "assets" {
  for_each    = toset([for file in fileset(local.assets, "**") : file if !strcontains(file, "__pycache__/") && !endswith(file, ".pyc")])
  bucket      = aws_s3_bucket.artifacts.id
  key         = "assets/${each.value}"
  source      = "${local.assets}/${each.value}"
  source_hash = filesha256("${local.assets}/${each.value}")
}
resource "aws_ssm_parameter" "secrets" {
  for_each = toset(["dc", "windows", "collector"])
  name     = "/range-lab/${local.name}/${each.key}"
  type     = "SecureString"
  value    = local.machine_secrets[each.key]
}
resource "aws_ssm_parameter" "accounts" {
  for_each = local.account_tiers
  name     = "/range-lab/${local.name}/accounts/${each.key}"
  type     = "SecureString"
  value    = jsonencode([for username in each.value : { username = username, password = random_password.account[username].result }])
}
# The DC publishes a small reference to an encrypted S3 join object. The native
# Windows blob can exceed SSM's 8 KiB limit. Runtime references survive plans.
resource "aws_ssm_parameter" "join" {
  name  = "/range-lab/${local.name}/offline-join"
  type  = "SecureString"
  value = "pending"
  tier  = "Advanced"
  lifecycle { ignore_changes = [value] }
}
resource "aws_iam_role" "machine" {
  for_each           = toset(["dc", "windows", "collector"])
  name               = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }] })
}
resource "aws_iam_instance_profile" "machine" {
  for_each = aws_iam_role.machine
  name     = each.value.name
  role     = each.value.name
}
resource "aws_iam_role_policy" "bootstrap" {
  for_each = aws_iam_role.machine
  role     = each.value.id
  policy = jsonencode({ Version = "2012-10-17", Statement = concat([
    { Effect = "Allow", Action = ["s3:ListBucket"], Resource = aws_s3_bucket.artifacts.arn, Condition = { StringLike = { "s3:prefix" = ["assets/${each.key == "dc" ? "windows" : each.key}/*", "assets/${each.key == "dc" ? "windows" : each.key}/", "public/*"] } } },
    { Effect = "Allow", Action = ["s3:GetObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/assets/${each.key == "dc" ? "windows" : each.key}/*", "${aws_s3_bucket.artifacts.arn}/public/*"] },
    { Effect = "Allow", Action = ["s3:PutObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/status/${each.key}.json"] },
    { Effect = "Allow", Action = ["ssm:GetParameter"], Resource = [aws_ssm_parameter.secrets[each.key].arn] },
    # Management transport only; parameter access remains scoped to each role.
    { Sid = "TerraLabsManagement", Effect = "Allow", Action = ["ssm:UpdateInstanceInformation", "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"], Resource = "*" }
    ], each.key == "collector" ? [
    { Effect = "Allow", Action = ["s3:PutObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/public/ca.crt"] }
    ] : [], each.key == "dc" ? [
    { Effect = "Allow", Action = ["ssm:GetParameter"], Resource = [for p in aws_ssm_parameter.accounts : p.arn] },
    { Effect = "Allow", Action = ["ssm:PutParameter"], Resource = [aws_ssm_parameter.join.arn] },
    { Effect = "Allow", Action = ["s3:PutObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/private/offline-join/WIN01.txt"] }
    ] : [], each.key == "windows" ? [
    { Effect = "Allow", Action = ["ssm:GetParameter"], Resource = [aws_ssm_parameter.join.arn] },
    { Effect = "Allow", Action = ["s3:GetObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/status/dc.json", "${aws_s3_bucket.artifacts.arn}/private/offline-join/WIN01.txt"] }
  ] : []) })
}
resource "aws_ebs_volume" "collector_data" {
  availability_zone = var.availability_zone
  size              = var.collector_disk_gb
  type              = "gp3"
  encrypted         = true
  tags              = { Name = "${local.name}-elk-data" }
}
module "collector" {
  source            = "../../modules/aws/instance"
  name              = "${local.name}-collector"
  ami_id            = data.aws_ssm_parameter.linux_ami.value
  instance_type     = var.collector_instance_type
  subnet_id         = module.network.collector_subnet_id
  private_ip        = module.network.collector_ip
  security_group_id = module.network.collector_security_group_id
  instance_profile  = aws_iam_instance_profile.machine["collector"].name
  disk_gb           = 40
  user_data = templatefile("${path.module}/collector-user-data.sh.tftpl", {
    bucket         = aws_s3_bucket.artifacts.id, region = var.aws_region, secret_parameter = aws_ssm_parameter.secrets["collector"].name,
    data_volume    = aws_ebs_volume.collector_data.id, lab_id = local.name, collector_ip = module.network.collector_ip, retention = var.log_retention_days,
    expected_hosts = jsonencode({ dc = { name = "DC01", fqdn = "dc01.${var.domain_name}" }, windows = { name = "WIN01", fqdn = "win01.${var.domain_name}" } })
  })
  depends_on = [aws_s3_object.assets, aws_iam_role_policy.bootstrap]
}
resource "aws_volume_attachment" "collector_data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.collector_data.id
  instance_id = module.collector.id
}
module "domain_windows" {
  for_each          = local.hosts
  source            = "../../modules/aws/instance"
  name              = "${local.name}-${each.key}"
  ami_id            = data.aws_ami.windows.id
  instance_type     = each.value.instance_type
  disk_gb           = each.value.disk
  subnet_id         = module.network.endpoint_subnet_id
  private_ip        = each.value.ip
  security_group_id = each.value.sg
  instance_profile  = aws_iam_instance_profile.machine[each.key].name
  user_data = templatefile("${path.module}/windows-user-data.ps1.tftpl", {
    bootstrap_base64 = filebase64("${local.assets}/windows/Initialize-Domain.ps1"),
    settings_base64 = base64encode(jsonencode({
      schema             = "range-lab/v1", windows_profile = var.windows_profile, telemetry_profile = "domain", role = each.value.role, status_key = each.key,
      hostname           = each.value.hostname, domain_name = var.domain_name, domain_netbios_name = var.domain_netbios_name,
      dc_ip              = module.network.dc_ip, endpoint_ip = module.network.endpoint_ip, dns_forwarder = cidrhost(var.vpc_cidr, 2),
      bucket             = aws_s3_bucket.artifacts.id, region = var.aws_region, secret_parameter = aws_ssm_parameter.secrets[each.key].name,
      account_parameters = { for tier, p in aws_ssm_parameter.accounts : tier => p.name }, join_parameter = aws_ssm_parameter.join.name,
      lab_id             = local.name, collector_ip = module.network.collector_ip, admin_cidr = var.admin_allowed_cidr,
      asset_revision     = sha256(join("", [for file in sort(fileset(local.assets, "windows/**")) : filesha256("${local.assets}/${file}")]))
    }))
  })
  depends_on = [aws_s3_object.assets, aws_iam_role_policy.bootstrap]
}
