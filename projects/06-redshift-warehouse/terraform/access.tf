# The role that Redshift itself uses for COPY, UNLOAD and Spectrum.
data "aws_iam_policy_document" "warehouse_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["redshift-serverless.amazonaws.com", "redshift.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "warehouse" {
  name_prefix        = "de-labs-warehouse-"
  assume_role_policy = data.aws_iam_policy_document.warehouse_trust.json
}

data "aws_iam_policy_document" "warehouse" {
  statement {
    sid       = "FindFiles"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [aws_s3_bucket.lake.arn]
  }
  # Not private/, which the demo uses to show a refusal.
  statement {
    sid       = "ReadFiles"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.lake.arn}/raw/*", "${aws_s3_bucket.lake.arn}/export/*"]
  }
  statement {
    sid = "WriteExports"
    actions = [
      "s3:AbortMultipartUpload",
      "s3:DeleteObject", # for UNLOAD ... CLEANPATH
      "s3:ListMultipartUploadParts",
      "s3:PutObject",
    ]
    resources = ["${aws_s3_bucket.lake.arn}/export/*"]
  }
  statement {
    sid = "ExternalTables"
    actions = [
      "glue:BatchCreatePartition",
      "glue:BatchGetPartition",
      "glue:CreatePartition",
      "glue:CreateTable",
      "glue:DeleteTable",
      "glue:GetDatabase",
      "glue:GetDatabases",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:GetTable",
      "glue:GetTables",
    ]
    resources = [
      "arn:aws:glue:us-east-1:${local.account_id}:catalog",
      aws_glue_catalog_database.lake.arn,
      "arn:aws:glue:us-east-1:${local.account_id}:table/${aws_glue_catalog_database.lake.name}/*",
    ]
  }
}

resource "aws_iam_role_policy" "warehouse" {
  name   = "lake"
  role   = aws_iam_role.warehouse.id
  policy = data.aws_iam_policy_document.warehouse.json
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_role" {
  triggers_replace = aws_iam_role.warehouse.arn
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
