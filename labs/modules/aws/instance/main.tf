variable "name" { type = string }
variable "ami_id" { type = string }
variable "instance_type" { type = string }
variable "subnet_id" { type = string }
variable "private_ip" { type = string }
variable "security_group_id" { type = string }
variable "instance_profile" { type = string }
variable "user_data" { type = string }
variable "disk_gb" { type = number }
variable "host_id" {
  type    = string
  default = null
}

output "host_id" { value = aws_instance.machine.host_id }
output "tenancy" { value = aws_instance.machine.tenancy }

resource "aws_instance" "machine" {
  ami                         = var.ami_id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  private_ip                  = var.private_ip
  associate_public_ip_address = true
  vpc_security_group_ids      = [var.security_group_id]
  iam_instance_profile        = var.instance_profile
  host_id                     = var.host_id
  tenancy                     = var.host_id != null ? "host" : "default"
  user_data                   = var.user_data
  user_data_replace_on_change = true
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.disk_gb
    encrypted             = true
    delete_on_termination = true
  }
  tags = { Name = var.name }
}
output "id" { value = aws_instance.machine.id }
output "public_ip" { value = aws_instance.machine.public_ip }
output "private_ip" { value = aws_instance.machine.private_ip }
