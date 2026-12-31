output "bucket" {
  value = aws_s3_bucket.lake.id
}

output "database" {
  value = aws_glue_catalog_database.shop.name
}

output "crawler" {
  value = aws_glue_crawler.clicks.name
}

output "engineers" {
  value = aws_athena_workgroup.engineers.name
}

output "analysts" {
  value = aws_athena_workgroup.analysts.name
}

output "analyst_role_arn" {
  value = aws_iam_role.analyst.arn
}
