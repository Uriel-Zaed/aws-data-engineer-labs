# A private network without internet access. DMS reaches Aurora directly, and S3 and Secrets
# Manager through endpoints. The DMS guide requires such a route since version 3.4.7.
data "aws_region" "current" {}

resource "aws_vpc" "this" {
  cidr_block           = "10.11.0.0/24"
  enable_dns_support   = true
  enable_dns_hostnames = true # so that the usual name of Secrets Manager leads to our endpoint
  tags                 = { Name = "de-labs-migration" }
}

# Aurora and DMS both want subnets in at least two availability zones.
resource "aws_subnet" "private" {
  for_each = {
    us-east-1a = "10.11.0.0/26"
    us-east-1b = "10.11.0.64/26"
  }
  vpc_id            = aws_vpc.this.id
  availability_zone = each.key
  cidr_block        = each.value
  tags              = { Name = "de-labs-migration-${each.key}" }
}

# Free: a route in the route table.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_vpc.this.main_route_table_id]
}

# $0.01 an hour: a network interface. One is enough, because both subnets can reach it.
resource "aws_vpc_endpoint" "secrets" {
  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${data.aws_region.current.region}.secretsmanager"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [aws_subnet.private["us-east-1a"].id]
  security_group_ids  = [aws_security_group.this["secrets"].id]
  private_dns_enabled = true
}

resource "aws_security_group" "this" {
  for_each = {
    database = "Aurora: only DMS may connect"
    dms      = "DMS: no inbound rules"
    secrets  = "Secrets Manager endpoint: only DMS may connect"
  }
  name        = "de-labs-migration-${each.key}"
  description = each.value
  vpc_id      = aws_vpc.this.id
}

# DMS may talk to the database and to the two endpoints, and to nothing else.
locals {
  connections = {
    database = 5432
    secrets  = 443
  }
}

resource "aws_vpc_security_group_egress_rule" "from_dms" {
  for_each                     = local.connections
  security_group_id            = aws_security_group.this["dms"].id
  referenced_security_group_id = aws_security_group.this[each.key].id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_vpc_security_group_ingress_rule" "from_dms" {
  for_each                     = local.connections
  security_group_id            = aws_security_group.this[each.key].id
  referenced_security_group_id = aws_security_group.this["dms"].id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_vpc_security_group_egress_rule" "dms_to_s3" {
  security_group_id = aws_security_group.this["dms"].id
  prefix_list_id    = aws_vpc_endpoint.s3.prefix_list_id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}
