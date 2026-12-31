data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["kinesisanalytics.amazonaws.com"] # the old name of the service
    }
  }
}

resource "aws_iam_role" "flink" {
  name_prefix        = "de-labs-flink-"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

data "aws_iam_policy_document" "flink" {
  statement {
    sid       = "ReadTheCode"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.code.arn}/${aws_s3_object.code.key}"]
  }
  statement {
    sid = "ReadOrders"
    actions = [
      "kinesis:DescribeStream",
      "kinesis:DescribeStreamSummary",
      "kinesis:GetRecords",
      "kinesis:GetShardIterator",
      "kinesis:ListShards",
    ]
    resources = [aws_kinesis_stream.stream["orders"].arn]
  }
  statement {
    sid       = "WriteResults"
    actions   = ["kinesis:DescribeStreamSummary", "kinesis:PutRecord", "kinesis:PutRecords"]
    resources = [aws_kinesis_stream.stream["results"].arn]
  }
  statement {
    sid       = "FindTheLog"
    actions   = ["logs:DescribeLogGroups", "logs:DescribeLogStreams"]
    resources = ["*"]
  }
  statement {
    sid       = "WriteTheLog"
    actions   = ["logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.flink.arn}:*"]
  }
}

resource "aws_iam_role_policy" "flink" {
  role   = aws_iam_role.flink.id
  policy = data.aws_iam_policy_document.flink.json
}

# A new role takes some seconds until every AWS service knows it.
resource "terraform_data" "wait_for_roles" {
  triggers_replace = aws_iam_role_policy.flink.id
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
