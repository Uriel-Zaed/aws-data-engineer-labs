resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-migration-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# DMS writes its log to a group with this name. Creating it first means that it is deleted too.
resource "aws_cloudwatch_log_group" "dms" {
  name              = "dms-tasks-de-labs-migration"
  retention_in_days = 1
}

resource "aws_dms_replication_subnet_group" "this" {
  replication_subnet_group_id          = "de-labs-migration"
  replication_subnet_group_description = "Private subnets for DMS"
  subnet_ids                           = [for subnet in aws_subnet.private : subnet.id]
  depends_on                           = [terraform_data.wait_for_roles]
}

# The server that does the copying: it reads from the source, and writes to the target.
resource "aws_dms_replication_instance" "this" {
  replication_instance_id     = "de-labs-migration"
  replication_instance_class  = "dms.t3.small" # the smallest on offer, $0.04 an hour
  engine_version              = "3.6.1"        # PostgreSQL 17 needs at least 3.5.4
  allocated_storage           = 5              # GB, for logs and changes that wait
  multi_az                    = false          # true would add a standby in another zone
  publicly_accessible         = false
  auto_minor_version_upgrade  = false
  apply_immediately           = true
  replication_subnet_group_id = aws_dms_replication_subnet_group.this.id
  vpc_security_group_ids      = [aws_security_group.this["dms"].id]
  depends_on                  = [aws_cloudwatch_log_group.dms]
}

resource "aws_dms_endpoint" "source" {
  endpoint_id                     = "de-labs-migration-source"
  endpoint_type                   = "source"
  engine_name                     = "aurora-postgresql"
  database_name                   = aws_rds_cluster.shop.database_name
  ssl_mode                        = "require" # Aurora PostgreSQL 17 refuses unencrypted connections
  secrets_manager_arn             = aws_secretsmanager_secret.dms.arn
  secrets_manager_access_role_arn = aws_iam_role.endpoint["source"].arn

  postgres_settings {
    plugin_name  = "test-decoding" # built into PostgreSQL, so there is nothing to install
    capture_ddls = false           # true needs a trigger in the source, made by an administrator
  }
  depends_on = [aws_secretsmanager_secret_version.dms, terraform_data.wait_for_roles]
}

resource "aws_dms_s3_endpoint" "target" {
  endpoint_id             = "de-labs-migration-target"
  endpoint_type           = "target"
  bucket_name             = aws_s3_bucket.lake.id
  service_access_role_arn = aws_iam_role.endpoint["target"].arn

  data_format              = "parquet"
  parquet_version          = "parquet-2-0" # keeps microseconds
  include_op_for_full_load = true          # an Op column in the full copy as well, always I
  timestamp_column_name    = "committed_at"

  # A file of changes is written when either limit is reached. Short here, so that the demo does
  # not wait. In production, larger files are cheaper to query.
  cdc_max_batch_interval = 10    # seconds
  cdc_min_file_size      = 32000 # KB
  depends_on             = [terraform_data.wait_for_roles]
}

# What to copy, and how. The demo starts it, because the tables have to exist first.
resource "aws_dms_replication_task" "this" {
  replication_task_id      = "de-labs-migration"
  migration_type           = "full-load-and-cdc"
  replication_instance_arn = aws_dms_replication_instance.this.replication_instance_arn
  source_endpoint_arn      = aws_dms_endpoint.source.endpoint_arn
  target_endpoint_arn      = aws_dms_s3_endpoint.target.endpoint_arn
  table_mappings           = file("${path.module}/table-mappings.json")
  start_replication_task   = false

  replication_task_settings = jsonencode({
    Logging = { EnableLogging = true }
    FullLoadSettings = {
      TargetTablePrepMode             = "DO_NOTHING"
      StopTaskCachedChangesApplied    = false # go on with the changes after the full copy
      StopTaskCachedChangesNotApplied = false
    }
  })

  # DMS must still reach the database and the bucket while the task is being stopped.
  depends_on = [
    aws_rds_cluster_instance.writer,
    aws_vpc_endpoint.secrets,
    aws_vpc_security_group_egress_rule.dms_to_s3,
    aws_vpc_security_group_egress_rule.from_dms,
    aws_vpc_security_group_ingress_rule.from_dms,
  ]
}
