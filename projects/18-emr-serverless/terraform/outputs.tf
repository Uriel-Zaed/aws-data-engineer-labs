output "application" {
  value = aws_emrserverless_application.spark.id
}

output "bucket" {
  value = aws_s3_bucket.data.id
}

output "job_role" {
  value      = aws_iam_role.job.arn
  depends_on = [terraform_data.wait_for_roles]
}

output "script" {
  value = "s3://${aws_s3_bucket.data.id}/${aws_s3_object.job.key}"
}
