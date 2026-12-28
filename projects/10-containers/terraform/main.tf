data "aws_region" "current" {}

resource "aws_s3_bucket" "files" {
  bucket_prefix = "de-labs-containers-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The default VPC is enough: its public subnets give the containers a way to ECR and S3 without a
# NAT gateway, which would cost more per hour than all the containers together.
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

# The containers have a public IP address, but nothing can connect to them.
resource "aws_security_group" "containers" {
  name_prefix = "de-labs-containers-"
  description = "Outbound HTTPS only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.containers.id
  description       = "ECR, S3 and CloudWatch Logs"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_cloudwatch_log_group" "containers" {
  name              = "/de-labs/containers"
  retention_in_days = 1
}
