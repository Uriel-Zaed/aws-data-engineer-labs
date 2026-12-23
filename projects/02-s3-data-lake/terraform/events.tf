# Tell a queue about every Parquet file that arrives in raw/.
resource "aws_sqs_queue" "arrivals" {
  name_prefix               = "de-labs-arrivals-"
  sqs_managed_sse_enabled   = true
  message_retention_seconds = 3600
}

data "aws_iam_policy_document" "arrivals" {
  statement {
    sid       = "OnlyFromTheLake"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.arrivals.arn]
    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_s3_bucket.this["lake"].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sqs_queue_policy" "arrivals" {
  queue_url = aws_sqs_queue.arrivals.id
  policy    = data.aws_iam_policy_document.arrivals.json
}

resource "aws_s3_bucket_notification" "lake" {
  bucket     = aws_s3_bucket.this["lake"].id
  depends_on = [aws_sqs_queue_policy.arrivals]

  queue {
    queue_arn     = aws_sqs_queue.arrivals.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "raw/"
    filter_suffix = ".parquet"
  }
}
