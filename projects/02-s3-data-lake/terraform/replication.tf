# Copy curated/ to a second bucket. Same region here (SRR), which avoids transfer charges;
# cross-region replication (CRR) only needs a destination bucket in another region.
data "aws_iam_policy_document" "replication_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "replication" {
  name_prefix        = "de-labs-replication-"
  assume_role_policy = data.aws_iam_policy_document.replication_trust.json
}

data "aws_iam_policy_document" "replication" {
  statement {
    sid       = "ReadReplicationSetup"
    actions   = ["s3:GetReplicationConfiguration", "s3:ListBucket"]
    resources = [aws_s3_bucket.this["lake"].arn]
  }
  statement {
    sid = "ReadSourceVersions"
    actions = [
      "s3:GetObjectVersionForReplication",
      "s3:GetObjectVersionAcl",
      "s3:GetObjectVersionTagging",
    ]
    resources = ["${aws_s3_bucket.this["lake"].arn}/curated/*"]
  }
  statement {
    sid       = "WriteReplicas"
    actions   = ["s3:ReplicateObject", "s3:ReplicateDelete", "s3:ReplicateTags"]
    resources = ["${aws_s3_bucket.this["replica"].arn}/curated/*"]
  }
  statement {
    sid       = "UseTheKey"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.lake.arn]
  }
}

resource "aws_iam_role_policy" "replication" {
  name   = "replication"
  role   = aws_iam_role.replication.id
  policy = data.aws_iam_policy_document.replication.json
}

resource "aws_s3_bucket_replication_configuration" "lake" {
  bucket     = aws_s3_bucket.this["lake"].id
  role       = aws_iam_role.replication.arn
  depends_on = [aws_s3_bucket_versioning.this, aws_iam_role_policy.replication]

  rule {
    id     = "curated"
    status = "Enabled"
    filter {
      prefix = "curated/"
    }
    delete_marker_replication {
      status = "Disabled" # a delete in the lake does not remove the copy
    }
    source_selection_criteria {
      sse_kms_encrypted_objects {
        status = "Enabled" # objects encrypted with KMS are skipped unless you ask for them
      }
    }
    destination {
      bucket        = aws_s3_bucket.this["replica"].arn
      storage_class = "STANDARD"
      encryption_configuration {
        replica_kms_key_id = aws_kms_key.lake.arn
      }
    }
  }
}
