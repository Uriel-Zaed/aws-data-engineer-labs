# The lake and its replica share the same protection, so both come from one map.
locals {
  buckets = {
    lake    = aws_s3_bucket.this["lake"]
    replica = aws_s3_bucket.this["replica"]
  }
}

resource "aws_kms_key" "lake" {
  description             = "Encrypts the data lake"
  enable_key_rotation     = true
  deletion_window_in_days = 7 # the shortest AWS allows; a key waiting for deletion is free
}

resource "aws_s3_bucket" "this" {
  for_each      = toset(["lake", "replica"])
  bucket_prefix = "de-labs-${each.key}-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = local.buckets
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = local.buckets
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.lake.arn
    }
    bucket_key_enabled = true # one KMS call covers many objects, which cuts KMS costs
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = local.buckets
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

data "aws_iam_policy_document" "bucket" {
  for_each = local.buckets

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value.arn, "${each.value.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # The lake lets the analyst in only through the access point, whose own policy decides the rest.
  dynamic "statement" {
    for_each = each.key == "lake" ? [1] : []
    content {
      sid       = "AnalystOnlyThroughAccessPoint"
      actions   = ["s3:GetObject", "s3:ListBucket"]
      resources = [each.value.arn, "${each.value.arn}/*"]
      principals {
        type        = "AWS"
        identifiers = [aws_iam_role.analyst.arn]
      }
      condition {
        test     = "StringEquals"
        variable = "s3:DataAccessPointArn"
        values   = [aws_s3_access_point.analyst.arn]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  for_each   = local.buckets
  bucket     = each.value.id
  policy     = data.aws_iam_policy_document.bucket[each.key].json
  depends_on = [aws_s3_bucket_public_access_block.this]
}

resource "aws_s3_bucket_lifecycle_configuration" "lake" {
  bucket     = aws_s3_bucket.this["lake"].id
  depends_on = [aws_s3_bucket_versioning.this]

  rule {
    id     = "age-out-raw-data"
    status = "Enabled"
    filter {
      prefix = "raw/"
    }
    transition {
      days          = 30
      storage_class = "STANDARD_IA"
    }
    transition {
      days          = 90
      storage_class = "GLACIER_IR"
    }
    expiration {
      days = 365
    }
  }

  rule {
    id     = "clean-up"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}
