output "workgroup" {
  value      = aws_redshiftserverless_workgroup.this.workgroup_name
  depends_on = [aws_redshiftserverless_usage_limit.compute] # no queries before the limit exists
}

output "database" {
  value = aws_redshiftserverless_namespace.this.db_name
}

output "admin_secret_arn" {
  value = aws_redshiftserverless_namespace.this.admin_password_secret_arn
}

output "bucket" {
  value = aws_s3_bucket.lake.id
}

output "role_arn" {
  value = aws_iam_role.warehouse.arn
}

output "glue_database" {
  value = aws_glue_catalog_database.lake.name
}
