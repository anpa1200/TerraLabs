resource "random_id" "suffix" { byte_length = 4 }
resource "random_password" "secret" {
  for_each = toset(["elastic", "kibana", "writer", "ingest"])
  length   = 48
  special  = false
}
locals {
  name   = "${var.lab_name}-${random_id.suffix.hex}"
  assets = "${path.module}/../../common"
  server = var.windows_profile == "windows-server-2025"
  windows_settings = jsonencode({
    schema           = "range-lab/v1"
    windows_profile  = var.windows_profile
    bucket           = aws_s3_bucket.artifacts.id
    region           = var.aws_region
    secret_parameter = aws_ssm_parameter.secrets["windows"].name
    lab_id           = local.name
    collector_ip     = module.network.collector_ip
    admin_cidr       = var.admin_allowed_cidr
    asset_revision   = sha256(join("", [for file in sort(fileset(local.assets, "windows/**")) : filesha256("${local.assets}/${file}")]))
  })
  windows_user_data = local.server ? templatefile("${path.module}/windows-server-user-data.ps1.tftpl", {
    settings_base64  = base64encode(local.windows_settings)
    bootstrap_base64 = filebase64("${local.assets}/windows/Initialize-Server.ps1")
  }) : local.windows_settings
  collector_secrets = jsonencode({
    elastic_password = random_password.secret["elastic"].result
    kibana_password  = random_password.secret["kibana"].result
    writer_password  = random_password.secret["writer"].result
    ingest_password  = random_password.secret["ingest"].result
  })
  windows_secrets = jsonencode({
    admin_username  = var.windows_admin_username
    admin_password  = var.windows_admin_password
    ingest_password = random_password.secret["ingest"].result
  })
}

module "network" {
  depends_on        = [module.dedicated_host]
  source            = "../../modules/aws/network"
  name              = local.name
  cidr              = var.vpc_cidr
  availability_zone = var.availability_zone
  admin_cidr        = var.admin_allowed_cidr
}

data "aws_ssm_parameter" "windows_server_ami" {
  count = local.server ? 1 : 0
  name  = "/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base"
}
data "aws_ami" "windows" {
  owners = local.server ? ["amazon"] : null
  filter {
    name   = "image-id"
    values = [local.server ? data.aws_ssm_parameter.windows_server_ami[0].value : var.windows_ami_id]
  }
  lifecycle {
    postcondition {
      condition     = !local.server || (startswith(self.name, "Windows_Server-2025-English-Full-Base-") && self.platform == "windows" && self.architecture == "x86_64")
      error_message = "The selected public parameter must resolve to the official AWS Windows Server 2025 Full Base x86_64 image."
    }
  }
}
data "aws_ssm_parameter" "linux_ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}
resource "aws_s3_bucket" "artifacts" {
  depends_on    = [module.dedicated_host]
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
  policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect    = "Deny", Principal = "*", Action = "s3:*",
    Resource  = [aws_s3_bucket.artifacts.arn, "${aws_s3_bucket.artifacts.arn}/*"],
    Condition = { Bool = { "aws:SecureTransport" = "false" } }
  }] })
}
resource "aws_s3_object" "assets" {
  for_each    = toset([for file in fileset(local.assets, "**") : file if !strcontains(file, "__pycache__/") && !endswith(file, ".pyc")])
  bucket      = aws_s3_bucket.artifacts.id
  key         = "assets/${each.value}"
  source      = "${local.assets}/${each.value}"
  source_hash = filesha256("${local.assets}/${each.value}")
}
resource "aws_ssm_parameter" "secrets" {
  depends_on = [module.dedicated_host]
  for_each   = toset(["windows", "collector"])
  name       = "/range-lab/${local.name}/${each.key}"
  type       = "SecureString"
  value      = each.key == "windows" ? local.windows_secrets : local.collector_secrets
}
resource "aws_iam_role" "machine" {
  depends_on = [module.dedicated_host]
  for_each   = toset(["windows", "collector"])
  name       = "${local.name}-${each.key}"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{
    Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole"
  }] })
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
    { Effect = "Allow", Action = ["s3:ListBucket"], Resource = aws_s3_bucket.artifacts.arn,
    Condition = { StringLike = { "s3:prefix" = ["assets/${each.key}/*", "assets/${each.key}/", "public/*"] } } },
    { Effect = "Allow", Action = ["s3:GetObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/assets/${each.key}/*", "${aws_s3_bucket.artifacts.arn}/public/*"] },
    { Effect = "Allow", Action = ["s3:PutObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/status/${each.key}.json"] },
    { Effect = "Allow", Action = ["ssm:GetParameter"], Resource = aws_ssm_parameter.secrets[each.key].arn }
    ], each.key == "collector" ? [
    { Effect = "Allow", Action = ["s3:PutObject"], Resource = ["${aws_s3_bucket.artifacts.arn}/public/ca.crt"] }
  ] : []) })
}

resource "aws_ebs_volume" "collector_data" {
  depends_on        = [module.dedicated_host]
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
    bucket           = aws_s3_bucket.artifacts.id
    region           = var.aws_region
    secret_parameter = aws_ssm_parameter.secrets["collector"].name
    data_volume      = aws_ebs_volume.collector_data.id
    lab_id           = local.name
    collector_ip     = module.network.collector_ip
    retention        = var.log_retention_days
  })
  depends_on = [aws_s3_object.assets, aws_iam_role_policy.bootstrap]
}
resource "aws_volume_attachment" "collector_data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.collector_data.id
  instance_id = module.collector.id
}
module "dedicated_host" {
  source            = "../../modules/aws/dedicated-host"
  name              = local.name
  availability_zone = var.availability_zone
  instance_type     = var.windows_instance_type
}

module "windows" {
  source            = "../../modules/aws/instance"
  name              = "${local.name}-windows"
  ami_id            = data.aws_ami.windows.id
  instance_type     = var.windows_instance_type
  host_id           = module.dedicated_host.id
  subnet_id         = module.network.endpoint_subnet_id
  private_ip        = module.network.endpoint_ip
  security_group_id = module.network.endpoint_security_group_id
  instance_profile  = aws_iam_instance_profile.machine["windows"].name
  disk_gb           = var.windows_disk_gb
  user_data         = local.windows_user_data
  depends_on        = [aws_s3_object.assets, aws_iam_role_policy.bootstrap]
}
