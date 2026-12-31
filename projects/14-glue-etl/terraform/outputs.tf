output "bucket" {
  value = aws_s3_bucket.lake.id
}

output "database" {
  value = aws_glue_catalog_database.shop.name
}

output "workgroup" {
  value = aws_athena_workgroup.check.name
}

# The demo must not start before the second trigger is there.
output "workflow" {
  value      = aws_glue_workflow.orders.name
  depends_on = [aws_glue_trigger.start, aws_glue_trigger.then]
}

output "jobs" {
  value = [for job in aws_glue_job.this : job.name]
}
