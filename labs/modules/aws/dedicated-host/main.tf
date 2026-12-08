variable "name" { type = string }
variable "availability_zone" { type = string }
variable "instance_type" { type = string }

# This host belongs to one deployment. Targeted placement prevents unrelated
# untargeted instances from consuming its capacity. No reservation is purchased.
resource "aws_ec2_host" "lab" {
  availability_zone = var.availability_zone
  instance_type     = var.instance_type
  auto_placement    = "off"
  host_recovery     = "off"
  tags              = { Name = "${var.name}-windows-host" }
}

output "id" { value = aws_ec2_host.lab.id }
output "instance_type" { value = aws_ec2_host.lab.instance_type }
output "auto_placement" { value = aws_ec2_host.lab.auto_placement }
