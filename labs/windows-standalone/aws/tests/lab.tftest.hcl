mock_provider "aws" {
  mock_resource "aws_ec2_host" {
    defaults = { id = "h-0123456789abcdef0" }
  }
  mock_data "aws_ami" {
    defaults = { id = "ami-0123456789abcdef0" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef1" }
  }
}
mock_provider "random" {
  mock_resource "random_id" {
    defaults = { hex = "a1b2c3d4" }
  }
  mock_resource "random_password" {
    defaults = { result = "MockOnlyNeverUseThisInDeployment123456789" }
  }
}

variables {
  availability_zone      = "us-east-1a"
  windows_ami_id         = "ami-0123456789abcdef0"
  admin_allowed_cidr     = "203.0.113.4/32"
  windows_admin_password = "Only-For-Terraform-Tests!123"
  image_prepared         = true
}

run "deployment_owns_windows_host" {
  command = apply
  assert {
    condition     = module.windows.host_id == module.dedicated_host.id && output.dedicated_host_id == "h-0123456789abcdef0"
    error_message = "Windows must use the host allocated in this deployment's state."
  }
  assert {
    condition     = module.dedicated_host.instance_type == var.windows_instance_type && module.dedicated_host.auto_placement == "off"
    error_message = "The host must support the Windows type and require targeted placement."
  }
  assert {
    condition     = output.dedicated_host_ownership == "deployment" && module.collector.tenancy == "default" && module.windows.tenancy == "host"
    error_message = "The deployment owns the Windows host; ELK continues to use standard tenancy."
  }
}

run "standalone_lab_plan" {
  command = plan
  assert {
    condition     = module.network.endpoint_ip == "10.50.20.10" && module.network.collector_ip == "10.50.10.10"
    error_message = "The target and collector must be in their separate lab subnets."
  }
  assert {
    condition     = aws_ssm_parameter.secrets["windows"].type == "SecureString" && aws_ssm_parameter.secrets["collector"].type == "SecureString"
    error_message = "Bootstrap credentials must use encrypted parameters."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.artifacts.block_public_policy && aws_s3_bucket_public_access_block.artifacts.restrict_public_buckets
    error_message = "Bootstrap artifacts must not be publicly readable."
  }
}

run "reject_public_management_access" {
  command = plan
  variables { admin_allowed_cidr = "0.0.0.0/0" }
  expect_failures = [var.admin_allowed_cidr]
}

run "reject_unprepared_windows_image" {
  command = plan
  variables { image_prepared = false }
  expect_failures = [var.image_prepared]
}

run "reject_zone_outside_selected_region" {
  command = plan
  variables { availability_zone = "us-east-10a" }
  expect_failures = [var.availability_zone]
}

run "official_server_image_and_bootstrap" {
  command = apply
  variables {
    windows_profile = "windows-server-2025"
    windows_ami_id  = ""
    image_prepared  = false
  }
  override_data {
    target = data.aws_ami.windows
    values = { id = "ami-0123456789abcdef1", name = "Windows_Server-2025-English-Full-Base-2026.12.01", platform = "windows", architecture = "x86_64" }
  }
  assert {
    condition     = data.aws_ssm_parameter.windows_server_ami[0].name == "/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base" && length(data.aws_ami.windows.owners) == 1 && contains(data.aws_ami.windows.owners, "amazon")
    error_message = "Server images must resolve from the AWS public parameter and be owned by Amazon."
  }
  assert {
    condition     = output.windows_ami_id == "ami-0123456789abcdef1" && output.windows_bootstrap_mode == "ec2launch-v2" && startswith(local.windows_user_data, "<powershell>") && length(local.windows_user_data) < 16384
    error_message = "AWS Server needs EC2Launch PowerShell user data within the EC2 size limit."
  }
  assert {
    condition     = !strcontains(local.windows_settings, var.windows_admin_password) && jsondecode(local.windows_settings).windows_profile == "windows-server-2025" && module.windows.host_id == module.dedicated_host.id
    error_message = "Server settings must retain the profile and dedicated placement without embedding the operator password."
  }
}

run "reject_wrong_server_image" {
  command = plan
  variables {
    windows_profile = "windows-server-2025"
    windows_ami_id  = ""
    image_prepared  = false
  }
  override_data {
    target = data.aws_ami.windows
    values = { id = "ami-0123456789abcdef1", name = "Windows_Server-2022-English-Full-Base-fixture", platform = "windows", architecture = "x86_64" }
  }
  expect_failures = [data.aws_ami.windows]
}
