output "cluster_arn" {
  value = aws_rds_cluster.shop.arn
}

output "admin_secret_arn" {
  value = aws_rds_cluster.shop.master_user_secret[0].secret_arn
}

output "dms_secret_arn" {
  value = aws_secretsmanager_secret.dms.arn
}

output "database_name" {
  value = aws_rds_cluster.shop.database_name
}

output "bucket" {
  value = aws_s3_bucket.lake.id
}

output "replication_instance_arn" {
  value = aws_dms_replication_instance.this.replication_instance_arn
}

output "source_endpoint_arn" {
  value = aws_dms_endpoint.source.endpoint_arn
}

output "target_endpoint_arn" {
  value = aws_dms_s3_endpoint.target.endpoint_arn
}

output "task_arn" {
  value = aws_dms_replication_task.this.replication_task_arn
}

output "log_group" {
  value = aws_cloudwatch_log_group.dms.name
}
