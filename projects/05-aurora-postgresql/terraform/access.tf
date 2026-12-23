# No rules at all, so nothing can connect to the database port. The Data API still works: it is
# guarded by IAM and by the secret, not by the network.
resource "aws_security_group" "database" {
  name        = "de-labs-aurora"
  description = "Aurora: no inbound and no outbound rules"
  vpc_id      = aws_vpc.this.id
}
