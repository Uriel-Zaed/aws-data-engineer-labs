resource "aws_db_subnet_group" "this" {
  name       = "de-labs-integrations"
  subnet_ids = aws_subnet.private[*].id
}

# The same settings as project 05, which explains them.
resource "aws_rds_cluster" "shop" {
  cluster_identifier = "de-labs-integrations"
  engine             = "aurora-postgresql"
  engine_version     = "17.11" # since version 17, Aurora refuses connections without TLS by default
  engine_mode        = "provisioned"
  database_name      = "shop"

  master_username             = "shop_admin"
  manage_master_user_password = true

  serverlessv2_scaling_configuration {
    min_capacity             = 0 # pauses when idle
    max_capacity             = 1 # the cost limit: $0.12 an hour
    seconds_until_auto_pause = 300
  }

  enable_http_endpoint   = true # the RDS Data API
  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [aws_security_group.database.id]
  storage_encrypted      = true

  engine_lifecycle_support = "open-source-rds-extended-support-disabled"

  # Destroy has to work unattended and leave nothing behind.
  skip_final_snapshot      = true
  deletion_protection      = false
  delete_automated_backups = true
  backup_retention_period  = 1
  apply_immediately        = true
}

resource "aws_rds_cluster_instance" "writer" {
  identifier                   = "de-labs-integrations-writer"
  cluster_identifier           = aws_rds_cluster.shop.id
  engine                       = aws_rds_cluster.shop.engine
  engine_version               = aws_rds_cluster.shop.engine_version
  instance_class               = "db.serverless"
  publicly_accessible          = false
  auto_minor_version_upgrade   = false
  performance_insights_enabled = false
}

# Redshift signs in as its own user, who may only read, instead of the administrator. The password
# is ephemeral and write-only: it goes to Secrets Manager and never into Terraform's state.
ephemeral "aws_secretsmanager_random_password" "reader" {
  password_length     = 40
  exclude_punctuation = true # the demo writes it into a CREATE ROLE statement
}

resource "aws_secretsmanager_secret" "reader" {
  name_prefix             = "de-labs-integrations-reader-"
  description             = "The PostgreSQL user that Redshift federated queries sign in with"
  recovery_window_in_days = 0 # delete at once instead of after 7 to 30 days
}

# CREATE EXTERNAL SCHEMA uses username and password. The other keys are what the console adds to a
# secret of the type "Credentials for RDS database", which the Redshift guide asks for.
resource "aws_secretsmanager_secret_version" "reader" {
  secret_id = aws_secretsmanager_secret.reader.id
  secret_string_wo = jsonencode({
    username = "redshift_reader"
    password = ephemeral.aws_secretsmanager_random_password.reader.random_password
    engine   = "postgres"
    host     = aws_rds_cluster.shop.endpoint
    port     = 5432
    dbname   = aws_rds_cluster.shop.database_name
  })
  secret_string_wo_version = 1 # raise this to set a new password
}
