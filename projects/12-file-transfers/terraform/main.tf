data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

# Partners deliver to the first bucket, and DataSync keeps a copy of it in the second.
resource "aws_s3_bucket" "this" {
  for_each      = toset(["landing", "lake"])
  bucket_prefix = "de-labs-transfer-${each.key}-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
