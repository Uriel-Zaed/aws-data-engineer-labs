data "aws_caller_identity" "current" {}

# One bucket for incoming/, curated/ and rejected/.
resource "aws_s3_bucket" "files" {
  bucket_prefix = "de-labs-pipeline-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "files" {
  bucket                  = aws_s3_bucket.files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# The function writes to the same bucket. Without the prefix its own output would call it again, and
# that would never end.
resource "aws_s3_bucket_notification" "files" {
  bucket     = aws_s3_bucket.files.id
  depends_on = [aws_lambda_permission.s3]

  lambda_function {
    lambda_function_arn = aws_lambda_function.pipeline.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "incoming/"
    filter_suffix       = ".csv"
  }
}

# Which content of which file was finished last.
resource "aws_dynamodb_table" "done" {
  name         = "de-labs-pipeline-done"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "file"

  attribute {
    name = "file"
    type = "S"
  }
}

# Events that failed every attempt end up here, with the error.
resource "aws_sqs_queue" "failed" {
  name                      = "de-labs-pipeline-failed"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 3600
}
