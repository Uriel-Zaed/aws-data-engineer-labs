# Everything private: no internet gateway, no NAT gateway. SQL arrives through the two Data APIs,
# which do not use this network. Only Redshift's own connections to Aurora do.
data "aws_availability_zones" "usable" {
  state            = "available"
  exclude_zone_ids = ["use1-az3"] # an old zone that many newer services do not support

  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"] # leaves out Local Zones
  }
}

resource "aws_vpc" "this" {
  cidr_block           = "10.70.0.0/24"
  enable_dns_support   = true
  enable_dns_hostnames = true # the private name of the endpoint below needs both
  tags                 = { Name = "de-labs-integrations" }
}

# Redshift Serverless needs three zones with enhanced VPC routing, and 9 free addresses in each.
resource "aws_subnet" "private" {
  count             = 3
  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet(aws_vpc.this.cidr_block, 2, count.index)
  availability_zone = data.aws_availability_zones.usable.names[count.index]
  tags              = { Name = "de-labs-integrations-${count.index}" }
}

# Terraform removes the "allow everything out" rule that AWS adds to a new security group, so each
# group starts closed. The rules below are the only traffic there is.
resource "aws_security_group" "warehouse" {
  name        = "de-labs-integrations-warehouse"
  description = "Producer workgroup: out to Aurora and Secrets Manager, nothing in"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "database" {
  name        = "de-labs-integrations-database"
  description = "Aurora: PostgreSQL from the producer workgroup, nothing out"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "endpoint" {
  name        = "de-labs-integrations-endpoint"
  description = "Secrets Manager endpoint: HTTPS from the producer workgroup, nothing out"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "closed" {
  name        = "de-labs-integrations-closed"
  description = "Consumer workgroup: no traffic, SQL goes through the Data API"
  vpc_id      = aws_vpc.this.id
}

locals {
  paths = {
    database = { group = aws_security_group.database.id, port = 5432 }
    endpoint = { group = aws_security_group.endpoint.id, port = 443 }
  }
}

resource "aws_vpc_security_group_egress_rule" "warehouse" {
  for_each                     = local.paths
  security_group_id            = aws_security_group.warehouse.id
  referenced_security_group_id = each.value.group
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
}

resource "aws_vpc_security_group_ingress_rule" "from_warehouse" {
  for_each                     = local.paths
  security_group_id            = each.value.group
  referenced_security_group_id = aws_security_group.warehouse.id
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
}

# With enhanced VPC routing Redshift reads the database password through this network, which has no
# way to the public address of Secrets Manager. $0.01 an hour, in one zone only.
resource "aws_vpc_endpoint" "secrets" {
  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.us-east-1.secretsmanager"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [aws_subnet.private[0].id]
  security_group_ids  = [aws_security_group.endpoint.id]
  private_dns_enabled = true
  tags                = { Name = "de-labs-integrations-secrets" }
}
