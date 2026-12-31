locals {
  glue = "arn:aws:glue:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["glue.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "job" {
  name_prefix        = "de-labs-glue-job-"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

# The managed policy AWSGlueServiceRole allows glue:* on everything. This is only what we need.
data "aws_iam_policy_document" "job" {
  statement {
    sid       = "ListTheBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [aws_s3_bucket.lake.arn]
  }
  statement {
    sid       = "ReadInput"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.lake.arn}/raw/*", "${aws_s3_bucket.lake.arn}/scripts/*"]
  }
  statement {
    sid = "WriteResults"
    actions = [
      "s3:AbortMultipartUpload",
      "s3:DeleteObject",
      "s3:GetObject",
      "s3:ListMultipartUploadParts",
      "s3:PutObject",
    ]
    resources = [
      for folder in ["curated", "draft", "rejected", "temp"] : "${aws_s3_bucket.lake.arn}/${folder}/*"
    ]
  }
  statement {
    sid = "KeepTheCatalogUpToDate"
    actions = [
      "glue:BatchCreatePartition",
      "glue:BatchGetPartition",
      "glue:CreatePartition",
      "glue:CreateTable",
      "glue:GetDatabase",
      "glue:GetPartition",
      "glue:GetPartitions",
      "glue:GetTable",
      "glue:GetTables",
      "glue:UpdatePartition",
      "glue:UpdateTable",
    ]
    resources = [
      "${local.glue}:catalog",
      "${local.glue}:database/${aws_glue_catalog_database.shop.name}",
      "${local.glue}:table/${aws_glue_catalog_database.shop.name}/*",
    ]
  }
  statement {
    sid       = "UseTheBookmark"
    actions   = ["glue:*JobBookmark*", "glue:GetJob", "glue:GetJobRun", "glue:GetJobRuns"]
    resources = ["${local.glue}:job/de-labs-*"]
  }
  statement {
    sid       = "ShareNotesInTheWorkflow"
    actions   = ["glue:GetWorkflowRunProperties", "glue:PutWorkflowRunProperties"]
    resources = ["${local.glue}:workflow/de-labs-*"]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for group in aws_cloudwatch_log_group.jobs : "${group.arn}:*"]
  }
}

resource "aws_iam_role_policy" "job" {
  name   = "job"
  role   = aws_iam_role.job.id
  policy = data.aws_iam_policy_document.job.json
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  depends_on = [aws_iam_role_policy.job]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
