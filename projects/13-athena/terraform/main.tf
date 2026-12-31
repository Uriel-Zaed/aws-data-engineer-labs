data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# raw/ holds CSV files as they arrive, curated/ what we make of them, results/ answers to queries.
resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-athena-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Athena never deletes the results of queries, so they would pile up.
resource "aws_s3_bucket_lifecycle_configuration" "results" {
  bucket = aws_s3_bucket.lake.id
  rule {
    id     = "delete-old-results"
    status = "Enabled"
    filter {
      prefix = "results/"
    }
    expiration {
      days = 1
    }
  }
}
