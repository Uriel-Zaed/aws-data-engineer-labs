# Redshift needs a VPC even though nothing here connects to it over the network: all SQL goes
# through the Data API. No internet gateway, no NAT and no firewall openings. A VPC is free.
data "aws_availability_zones" "usable" {
  state            = "available"
  exclude_zone_ids = ["use1-az3"] # an old zone that many newer services do not support

  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"] # leaves out Local Zones
  }
}

resource "aws_vpc" "this" {
  cidr_block = "10.60.0.0/24"
}

# Two zones are the minimum without enhanced VPC routing. With it, three are needed.
resource "aws_subnet" "this" {
  count             = 2
  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet(aws_vpc.this.cidr_block, 3, count.index)
  availability_zone = data.aws_availability_zones.usable.names[count.index]
}

# A security group without rules lets nothing in and nothing out.
resource "aws_security_group" "closed" {
  name_prefix = "de-labs-warehouse-"
  description = "Redshift workgroup: no traffic, SQL goes through the Data API"
  vpc_id      = aws_vpc.this.id
}

# The namespace holds the data: databases, users, encryption.
resource "aws_redshiftserverless_namespace" "this" {
  namespace_name        = "de-labs-warehouse"
  db_name               = "shop"
  admin_username        = "labadmin"
  manage_admin_password = true # Secrets Manager holds the password and is cleaned up with the namespace
  iam_roles             = [aws_iam_role.warehouse.arn]
  # Encrypted with an AWS-owned key by default. No log exports: their log groups would be left behind.
  depends_on = [terraform_data.wait_for_role]
}

# The workgroup is the compute, and the only expensive thing here.
resource "aws_redshiftserverless_workgroup" "this" {
  workgroup_name       = "de-labs-warehouse"
  namespace_name       = aws_redshiftserverless_namespace.this.namespace_name
  base_capacity        = 4 # RPU, the smallest size
  max_capacity         = 4 # never scale up
  publicly_accessible  = false
  enhanced_vpc_routing = false
  subnet_ids           = aws_subnet.this[*].id
  security_group_ids   = [aws_security_group.closed.id]

  config_parameter {
    parameter_key   = "max_query_execution_time"
    parameter_value = "300" # seconds; stops a runaway query
  }
  # Otherwise Redshift may create materialized views by itself, which would blur the comparisons.
  config_parameter {
    parameter_key   = "auto_mv"
    parameter_value = "false"
  }
}

# The last line of defence: after 4 RPU-hours ($1.50) the workgroup refuses queries.
resource "aws_redshiftserverless_usage_limit" "compute" {
  resource_arn  = aws_redshiftserverless_workgroup.this.arn
  usage_type    = "serverless-compute"
  amount        = 4
  period        = "monthly"
  breach_action = "deactivate"
}

resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-warehouse-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The external schema stores its tables here. Deleting the database deletes them too, which is why
# Terraform owns it instead of CREATE EXTERNAL DATABASE.
resource "aws_glue_catalog_database" "lake" {
  name = "de_labs_warehouse"
}
