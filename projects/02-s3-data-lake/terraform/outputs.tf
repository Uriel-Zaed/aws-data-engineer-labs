output "lake_bucket" {
  value = aws_s3_bucket.this["lake"].id
}

output "replica_bucket" {
  value = aws_s3_bucket.this["replica"].id
}

output "kms_key_arn" {
  value = aws_kms_key.lake.arn
}

output "access_point_arn" {
  value = aws_s3_access_point.analyst.arn
}

output "analyst_role_arn" {
  value = aws_iam_role.analyst.arn
}

output "queue_url" {
  value = aws_sqs_queue.arrivals.url
}
