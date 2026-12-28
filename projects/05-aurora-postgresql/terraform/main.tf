resource "aws_rds_cluster" "shop" {
  cluster_identifier = "de-labs-aurora"
  engine             = "aurora-postgresql"
  engine_version     = "17.11"       # has scale to zero, the Data API and pgvector 0.8.2
  engine_mode        = "provisioned" # Serverless v2 uses this mode too; "serverless" was v1
  database_name      = "shop"

  # RDS creates the password, keeps it in Secrets Manager and deletes it with the cluster.
  # It never reaches Terraform or its state.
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

  # Never pay extra to keep an old major version alive.
  engine_lifecycle_support = "open-source-rds-extended-support-disabled"

  # Destroy has to work unattended and leave nothing behind.
  skip_final_snapshot      = true
  deletion_protection      = false
  delete_automated_backups = true
  backup_retention_period  = 1 # the minimum; Aurora backups cannot be turned off
  apply_immediately        = true
}

# Enhanced monitoring and log exports stay off, because their log groups would outlive the cluster.
resource "aws_rds_cluster_instance" "writer" {
  identifier                   = "de-labs-aurora-writer"
  cluster_identifier           = aws_rds_cluster.shop.id
  engine                       = aws_rds_cluster.shop.engine
  engine_version               = aws_rds_cluster.shop.engine_version
  instance_class               = "db.serverless"
  publicly_accessible          = false
  auto_minor_version_upgrade   = false
  performance_insights_enabled = false
}
