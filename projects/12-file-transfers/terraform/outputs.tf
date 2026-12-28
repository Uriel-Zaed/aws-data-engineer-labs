output "landing_bucket" {
  value = aws_s3_bucket.this["landing"].id
}

output "lake_bucket" {
  value = aws_s3_bucket.this["lake"].id
}

output "server_id" {
  value = aws_transfer_server.sftp.id
}

output "endpoint" {
  value = aws_transfer_server.sftp.endpoint
}

output "log_group" {
  value = aws_cloudwatch_log_group.sftp.name
}

output "task_arn" {
  value = aws_datasync_task.copy.arn
}
