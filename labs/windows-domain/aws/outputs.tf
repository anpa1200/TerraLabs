output "lab_id" { value = local.name }
output "aws_region" { value = var.aws_region }
output "windows_profile" { value = var.windows_profile }
output "windows_ami_id" { value = data.aws_ami.windows.id }
output "windows_ami_name" { value = data.aws_ami.windows.name }
output "windows_instance_id" { value = module.domain_windows["windows"].id }
output "dc_instance_id" { value = module.domain_windows["dc"].id }
output "collector_instance_id" { value = module.collector.id }
output "windows_rdp_address" { value = module.domain_windows["windows"].public_ip }
output "dc_rdp_address" { value = module.domain_windows["dc"].public_ip }
output "domain_name" { value = var.domain_name }
output "domain_netbios_name" { value = var.domain_netbios_name }
output "domain_accounts" { value = { for tier, users in local.account_tiers : tier => { count = length(users), usernames = users } } }
output "domain_credentials_parameters" { value = { for tier, p in aws_ssm_parameter.accounts : tier => p.name } }
output "dc_recovery_credentials_parameter" { value = aws_ssm_parameter.secrets["dc"].name }
output "windows_credentials_parameter" { value = aws_ssm_parameter.secrets["windows"].name }
output "collector_credentials_parameter" { value = aws_ssm_parameter.secrets["collector"].name }
output "kibana_url" { value = "https://${module.collector.public_ip}" }
output "artifact_bucket" { value = aws_s3_bucket.artifacts.id }
output "ca_certificate" { value = "s3://${aws_s3_bucket.artifacts.id}/public/ca.crt" }
output "telemetry_hosts" { value = { dc = "DC01", windows = "WIN01" } }
output "telemetry_profile" { value = "domain" }
output "dedicated_host_ownership" { value = "none" }
