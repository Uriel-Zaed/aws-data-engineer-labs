# A private network with no way in or out: no internet gateway, no NAT gateway, no bastion.
# All of this is free. Queries arrive through the RDS Data API, which does not use this network.
resource "aws_vpc" "this" {
  cidr_block = "10.5.0.0/24"
  tags       = { Name = "de-labs-aurora" }
}

# Aurora requires subnets in at least two availability zones, even for a single instance.
resource "aws_subnet" "private" {
  for_each = {
    us-east-1a = "10.5.0.0/26"
    us-east-1b = "10.5.0.64/26"
  }
  vpc_id            = aws_vpc.this.id
  availability_zone = each.key
  cidr_block        = each.value
  tags              = { Name = "de-labs-aurora-${each.key}" }
}

resource "aws_db_subnet_group" "this" {
  name       = "de-labs-aurora"
  subnet_ids = [for subnet in aws_subnet.private : subnet.id]
}
