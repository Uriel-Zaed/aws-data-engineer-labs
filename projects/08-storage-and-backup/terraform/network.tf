# The default VPC is enough: its public subnets give the instances a way out without a NAT gateway.
data "aws_vpc" "default" {
  default = true
}

# Not every zone offers every instance type, so take the first two that do.
data "aws_ec2_instance_type_offerings" "instance" {
  location_type = "availability-zone"
  filter {
    name   = "instance-type"
    values = [local.instance_type]
  }
}

locals {
  instance_type = "t4g.micro"
  zones         = slice(sort(tolist(data.aws_ec2_instance_type_offerings.instance.locations)), 0, 2)
  servers       = { a = local.zones[0], b = local.zones[1] }
}

data "aws_subnet" "this" {
  for_each          = local.servers
  vpc_id            = data.aws_vpc.default.id
  availability_zone = each.value
  default_for_az    = true
}

# The instances accept no connections at all. They only call out: to Systems Manager and the
# package repository over HTTPS, and to EFS.
resource "aws_security_group" "servers" {
  name_prefix = "de-labs-servers-"
  description = "Outbound only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.servers.id
  description       = "Systems Manager and packages"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "nfs" {
  security_group_id            = aws_security_group.servers.id
  description                  = "EFS"
  referenced_security_group_id = aws_security_group.efs.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
}

resource "aws_security_group" "efs" {
  name_prefix = "de-labs-efs-"
  description = "NFS from the servers only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "nfs" {
  security_group_id            = aws_security_group.efs.id
  description                  = "NFS"
  referenced_security_group_id = aws_security_group.servers.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
}
