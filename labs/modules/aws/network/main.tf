variable "name" { type = string }
variable "cidr" { type = string }
variable "availability_zone" { type = string }
variable "admin_cidr" { type = string }
variable "enable_domain" {
  type    = bool
  default = false
}

locals {
  # Client-to-DC services only. RPC dynamic ports are Windows' default range.
  domain_ports = {
    dns_tcp      = ["tcp", 53, 53], dns_udp = ["udp", 53, 53],
    kerberos_tcp = ["tcp", 88, 88], kerberos_udp = ["udp", 88, 88],
    time         = ["udp", 123, 123], rpc = ["tcp", 135, 135],
    ldap_tcp     = ["tcp", 389, 389], ldap_udp = ["udp", 389, 389],
    smb          = ["tcp", 445, 445], password_tcp = ["tcp", 464, 464], password_udp = ["udp", 464, 464],
    catalog      = ["tcp", 3268, 3268], adws = ["tcp", 9389, 9389], dynamic_rpc = ["tcp", 49152, 65535]
  }
  dc_ip = cidrhost(aws_subnet.endpoint.cidr_block, 11)
}

resource "aws_vpc" "lab" {
  cidr_block           = var.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}
resource "aws_internet_gateway" "lab" { vpc_id = aws_vpc.lab.id }
resource "aws_subnet" "collector" {
  vpc_id            = aws_vpc.lab.id
  cidr_block        = cidrsubnet(var.cidr, 8, 10)
  availability_zone = var.availability_zone
  tags              = { Name = "${var.name}-collector" }
}
resource "aws_subnet" "endpoint" {
  vpc_id            = aws_vpc.lab.id
  cidr_block        = cidrsubnet(var.cidr, 8, 20)
  availability_zone = var.availability_zone
  tags              = { Name = "${var.name}-endpoint" }
}
resource "aws_route_table" "lab" {
  vpc_id = aws_vpc.lab.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.lab.id
  }
}
resource "aws_route_table_association" "collector" {
  subnet_id      = aws_subnet.collector.id
  route_table_id = aws_route_table.lab.id
}
resource "aws_route_table_association" "endpoint" {
  subnet_id      = aws_subnet.endpoint.id
  route_table_id = aws_route_table.lab.id
}
resource "aws_security_group" "endpoint" {
  name_prefix = "${var.name}-endpoint-"
  vpc_id      = aws_vpc.lab.id
  description = "RDP from the lab administrator only; HTTPS/HTTP for updates"
  dynamic "egress" {
    for_each = var.enable_domain ? local.domain_ports : {}
    content {
      protocol    = egress.value[0]
      from_port   = tonumber(egress.value[1])
      to_port     = tonumber(egress.value[2])
      cidr_blocks = ["${local.dc_ip}/32"]
    }
  }
  ingress {
    from_port   = 3389
    to_port     = 3389
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }
  egress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 5044
    to_port     = 5044
    protocol    = "tcp"
    cidr_blocks = [aws_subnet.collector.cidr_block]
  }
}
resource "aws_security_group" "collector" {
  name_prefix = "${var.name}-collector-"
  vpc_id      = aws_vpc.lab.id
  description = "Kibana HTTPS from administrator; ingestion from endpoint security group"
  dynamic "ingress" {
    for_each = var.enable_domain ? [1] : []
    content {
      from_port       = 5044
      to_port         = 5044
      protocol        = "tcp"
      security_groups = [aws_security_group.dc[0].id]
    }
  }
  ingress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }
  ingress {
    from_port       = 5044
    to_port         = 5044
    protocol        = "tcp"
    security_groups = [aws_security_group.endpoint.id]
  }
  egress {
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
output "collector_subnet_id" { value = aws_subnet.collector.id }
output "endpoint_subnet_id" { value = aws_subnet.endpoint.id }
output "collector_security_group_id" { value = aws_security_group.collector.id }
output "endpoint_security_group_id" { value = aws_security_group.endpoint.id }
output "collector_ip" { value = cidrhost(aws_subnet.collector.cidr_block, 10) }
output "endpoint_ip" { value = cidrhost(aws_subnet.endpoint.cidr_block, 10) }

resource "aws_security_group" "dc" {
  count       = var.enable_domain ? 1 : 0
  name_prefix = "${var.name}-dc-"
  vpc_id      = aws_vpc.lab.id
  description = "AD services from the member endpoint only; RDP from the operator"
  ingress {
    from_port   = 3389
    to_port     = 3389
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }
  dynamic "ingress" {
    for_each = local.domain_ports
    content {
      protocol        = ingress.value[0]
      from_port       = tonumber(ingress.value[1])
      to_port         = tonumber(ingress.value[2])
      security_groups = [aws_security_group.endpoint.id]
    }
  }
  dynamic "egress" {
    for_each = toset([80, 443])
    content {
      protocol    = "tcp"
      from_port   = egress.value
      to_port     = egress.value
      cidr_blocks = ["0.0.0.0/0"]
    }
  }
  egress {
    protocol    = "tcp"
    from_port   = 5044
    to_port     = 5044
    cidr_blocks = [aws_subnet.collector.cidr_block]
  }
  egress {
    protocol    = "udp"
    from_port   = 123
    to_port     = 123
    cidr_blocks = ["169.254.169.123/32"]
  }
}
output "dc_security_group_id" { value = var.enable_domain ? aws_security_group.dc[0].id : null }
output "dc_ip" { value = local.dc_ip }
