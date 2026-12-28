resource "aws_db_subnet_group" "this" {
  name       = "de-labs-migration"
  subnet_ids = [for subnet in aws_subnet.private : subnet.id]
}

# Without this PostgreSQL does not write enough in its log to tell others what changed. On an
# existing database, turning it on needs a restart.
resource "aws_rds_cluster_parameter_group" "logical" {
  name        = "de-labs-migration"
  family      = "aurora-postgresql17"
  description = "Logical replication, for change data capture"

  parameter {
    name         = "rds.logical_replication"
    value        = "1"
    apply_method = "pending-reboot"
  }
}

resource "aws_rds_cluster" "shop" {
  cluster_identifier              = "de-labs-migration"
  engine                          = "aurora-postgresql"
  engine_version                  = "17.11"
  engine_mode                     = "provisioned" # Serverless v2 uses this mode too
  database_name                   = "shop"
  db_cluster_parameter_group_name = aws_rds_cluster_parameter_group.logical.name

  # RDS creates the password and keeps it in Secrets Manager. Only the demo uses this user.
  master_username             = "shop_admin"
  manage_master_user_password = true

  serverlessv2_scaling_configuration {
    min_capacity = 0.5 # no pausing: an open replication connection keeps the cluster awake
    max_capacity = 1   # the cost limit: $0.12 an hour
  }

  enable_http_endpoint   = true # the RDS Data API, for the demo
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.this["database"].id]
  storage_encrypted      = true

  # Never pay extra to keep an old major version alive.
  engine_lifecycle_support = "open-source-rds-extended-support-disabled"

  # Destroy has to work unattended and leave nothing behind.
  skip_final_snapshot      = true
  deletion_protection      = false
  delete_automated_backups = true
  backup_retention_period  = 1
  apply_immediately        = true
}

resource "aws_rds_cluster_instance" "writer" {
  identifier                   = "de-labs-migration-writer"
  cluster_identifier           = aws_rds_cluster.shop.id
  engine                       = aws_rds_cluster.shop.engine
  engine_version               = aws_rds_cluster.shop.engine_version
  instance_class               = "db.serverless"
  publicly_accessible          = false
  auto_minor_version_upgrade   = false
  performance_insights_enabled = false
}

# DMS signs in as its own user, which the demo creates with this password. The password is
# ephemeral and write-only: it goes to Secrets Manager and never into Terraform's state.
ephemeral "aws_secretsmanager_random_password" "dms" {
  password_length     = 40
  exclude_punctuation = true # the demo writes it into a CREATE ROLE statement
}

resource "aws_secretsmanager_secret" "dms" {
  name_prefix             = "de-labs-migration-dms-"
  description             = "The PostgreSQL user that DMS signs in with"
  recovery_window_in_days = 0 # delete at once instead of after 7 to 30 days
}

resource "aws_secretsmanager_secret_version" "dms" {
  secret_id = aws_secretsmanager_secret.dms.id
  secret_string_wo = jsonencode({
    username = "dms_reader"
    password = ephemeral.aws_secretsmanager_random_password.dms.random_password
    host     = aws_rds_cluster.shop.endpoint
    port     = 5432
  })
  secret_string_wo_version = 1 # raise this to set a new password
}
