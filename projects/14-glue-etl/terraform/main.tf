data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# raw/ what the shop sends, draft/ checked but not judged yet, curated/ and rejected/ the results
resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-glue-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_glue_catalog_database" "shop" {
  name = "de_labs_glue"
}

# Only for the demo, which looks at the finished table with Athena.
resource "aws_athena_workgroup" "check" {
  name          = "de-labs-glue"
  force_destroy = true
  configuration {
    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.id}/results/"
    }
  }
}

# Glue jobs write to these groups, shared by all jobs of the account.
resource "aws_cloudwatch_log_group" "jobs" {
  for_each          = toset(["output", "error"])
  name              = "/aws-glue/jobs/${each.key}"
  retention_in_days = 1
}
