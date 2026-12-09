mock_provider "aws" {
  mock_data "aws_ami" {
    defaults = { id = "ami-0123456789abcdef0", name = "Windows_Server-2025-English-Full-Base-2026.12.01", platform = "windows", architecture = "x86_64" }
  }
  mock_data "aws_ssm_parameter" { defaults = { value = "ami-0123456789abcdef0" } }
}
mock_provider "random" {
  mock_resource "random_id" { defaults = { hex = "a1b2c3d4" } }
  mock_resource "random_password" { defaults = { result = "MockOnlyNeverUseThisInDeployment123456789" } }
}
variables {
  availability_zone      = "us-east-1a"
  admin_allowed_cidr     = "203.0.113.4/32"
  windows_admin_password = "Only-For-Terraform-Tests!123"
}
run "domain_topology_and_identity" {
  command = apply
  assert {
    condition     = length(module.domain_windows) == 2 && module.domain_windows["dc"].tenancy == "default" && module.domain_windows["windows"].tenancy == "default" && module.collector.tenancy == "default" && output.dedicated_host_ownership == "none"
    error_message = "The domain lab needs two Windows VMs plus ELK, with no Dedicated Host."
  }
  assert {
    condition     = length(random_password.account) == 44 && length(local.account_tiers.regular) == 30 && length(local.account_tiers.privileged) == 10 && length(local.account_tiers.admins) == 3 && local.account_tiers.forest_admin == ["god-admin"]
    error_message = "Four distinct account tiers must total 44 generated users."
  }
  assert {
    condition     = module.network.dc_ip == "10.60.20.11" && module.network.endpoint_ip == "10.60.20.10" && module.network.collector_ip == "10.60.10.10"
    error_message = "DC, member and collector private addresses must not collide."
  }
  assert {
    condition     = alltrue([for p in aws_ssm_parameter.accounts : p.type == "SecureString"]) && aws_ssm_parameter.join.type == "SecureString" && aws_ssm_parameter.join.tier == "Advanced"
    error_message = "Account passwords and offline join material must be encrypted parameters."
  }
  assert {
    condition     = alltrue([for host in keys(local.hosts) : length(templatefile("${path.module}/windows-user-data.ps1.tftpl", { bootstrap_base64 = filebase64("${local.assets}/windows/Initialize-Domain.ps1"), settings_base64 = base64encode(jsonencode({ example = "settings" })) })) < 14000])
    error_message = "Inline bootstrap must leave room under EC2's 16 KiB user-data limit for settings."
  }
  assert {
    condition     = alltrue([for statement in jsondecode(aws_iam_role_policy.bootstrap["windows"].policy).Statement : !contains(statement.Action, "ssm:PutParameter")]) && !strcontains(aws_iam_role_policy.bootstrap["windows"].policy, "/accounts/")
    error_message = "The member must never be able to read account-tier passwords or write join material."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.artifacts.block_public_policy && output.telemetry_hosts == { dc = "DC01", windows = "WIN01" }
    error_message = "Private artifacts and an explicit two-host readiness inventory are required."
  }
}
run "reject_public_management" {
  command = plan
  variables { admin_allowed_cidr = "0.0.0.0/0" }
  expect_failures = [var.admin_allowed_cidr]
}
run "reject_production_domain" {
  command = plan
  variables { domain_name = "production.example.com" }
  expect_failures = [var.domain_name]
}
run "reject_wrong_region_zone" {
  command = plan
  variables { availability_zone = "us-west-2a" }
  expect_failures = [var.availability_zone]
}
run "reject_unsupported_client_profile" {
  command = plan
  variables { windows_profile = "windows11-byol" }
  expect_failures = [var.windows_profile]
}
