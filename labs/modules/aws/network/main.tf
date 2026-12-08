variable "name" { type = string }
variable "cidr" { type = string }
variable "availability_zone" { type = string }
variable "admin_cidr" { type = string }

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
