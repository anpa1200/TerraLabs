mock_provider "aws" {}
variables {
  name              = "network-fixture"
  cidr              = "10.60.0.0/16"
  availability_zone = "us-east-1a"
  admin_cidr        = "203.0.113.4/32"
  enable_domain     = true
}
run "domain_ports_stay_private" {
  command = apply
  assert {
    condition     = alltrue([for rule in aws_security_group.dc[0].ingress : rule.from_port == 3389 ? toset(rule.cidr_blocks) == toset([var.admin_cidr]) : length(coalesce(rule.cidr_blocks, [])) == 0 && toset(rule.security_groups) == toset([aws_security_group.endpoint.id])])
    error_message = "Public domain service ports are forbidden; only endpoint SG may reach DC services."
  }
  assert {
    condition     = alltrue([for rule in aws_security_group.endpoint.egress : contains([53, 88, 123, 135, 389, 445, 464, 3268, 9389, 49152], rule.from_port) ? toset(rule.cidr_blocks) == toset(["10.60.20.11/32"]) : true])
    error_message = "Member AD egress must target only the DC private IP."
  }
}
run "standalone_has_no_dc" {
  command = plan
  variables { enable_domain = false }
  assert {
    condition     = length(aws_security_group.dc) == 0 && output.dc_security_group_id == null
    error_message = "Existing standalone networks must not receive domain services."
  }
}
