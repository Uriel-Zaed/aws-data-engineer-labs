data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  for_each           = toset(["pipeline", "bench"])
  name_prefix        = "de-labs-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

# It reads incoming/ and writes the other two folders, and cannot do it the other way around.
data "aws_iam_policy_document" "pipeline" {
  statement {
    sid       = "ReadIncoming"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.files.arn}/incoming/*"]
  }
  statement {
    sid       = "WriteResults"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.files.arn}/curated/*", "${aws_s3_bucket.files.arn}/rejected/*"]
  }
  statement {
    sid       = "RemoveOldRejects"
    actions   = ["s3:DeleteObject"]
    resources = ["${aws_s3_bucket.files.arn}/rejected/*"]
  }
  statement {
    sid       = "RememberWhatIsDone"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.done.arn]
  }
  statement {
    sid       = "ReportFailures"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.failed.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this["de-labs-pipeline"].arn}:*"]
  }
}

resource "aws_iam_role_policy" "pipeline" {
  name   = "pipeline"
  role   = aws_iam_role.this["pipeline"].id
  policy = data.aws_iam_policy_document.pipeline.json
}

data "aws_iam_policy_document" "bench" {
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for name, _ in local.bench : "${aws_cloudwatch_log_group.this["de-labs-bench-${name}"].arn}:*"]
  }
}

resource "aws_iam_role_policy" "bench" {
  name   = "logs"
  role   = aws_iam_role.this["bench"].id
  policy = data.aws_iam_policy_document.bench.json
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  triggers_replace = [for role in aws_iam_role.this : role.arn]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
