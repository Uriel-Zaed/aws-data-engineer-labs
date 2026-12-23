output "table_bucket_arn" {
  value = aws_s3tables_table_bucket.store.arn
}

output "analyst_role_arn" {
  value = aws_iam_role.analyst.arn
}
