# Firehose reads the stream, collects events for a while, and writes them to S3 as one Parquet file.
# There is no consumer to write, and nothing to scale. The price is the delay.
resource "aws_kinesis_firehose_delivery_stream" "lake" {
  name        = "de-labs-events-to-s3"
  destination = "extended_s3"
  depends_on  = [aws_iam_role_policy.firehose, terraform_data.wait_for_roles]

  kinesis_source_configuration {
    kinesis_stream_arn = aws_kinesis_stream.events.arn
    role_arn           = aws_iam_role.firehose.arn
  }

  extended_s3_configuration {
    role_arn            = aws_iam_role.firehose.arn
    bucket_arn          = aws_s3_bucket.lake.arn
    prefix              = "events/"
    error_output_prefix = "errors/!{firehose:error-output-type}/"
    buffering_interval  = 60             # seconds, or
    buffering_size      = 64             # MB, whatever comes first. 64 is the minimum for Parquet
    compression_format  = "UNCOMPRESSED" # because Parquet compresses by itself

    data_format_conversion_configuration {
      input_format_configuration {
        deserializer {
          open_x_json_ser_de {}
        }
      }
      output_format_configuration {
        serializer {
          parquet_ser_de {}
        }
      }
      schema_configuration {
        database_name = aws_glue_catalog_database.shop.name
        table_name    = aws_glue_catalog_table.events.name
        role_arn      = aws_iam_role.firehose.arn
      }
    }

    cloudwatch_logging_options {
      enabled         = true
      log_group_name  = aws_cloudwatch_log_group.firehose.name
      log_stream_name = aws_cloudwatch_log_stream.firehose.name
    }
  }
}

resource "aws_cloudwatch_log_group" "firehose" {
  name              = "/aws/kinesisfirehose/de-labs-events-to-s3"
  retention_in_days = 1
}

resource "aws_cloudwatch_log_stream" "firehose" {
  name           = "delivery"
  log_group_name = aws_cloudwatch_log_group.firehose.name
}

data "aws_iam_policy_document" "firehose_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["firehose.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "firehose" {
  name_prefix        = "de-labs-firehose-"
  assume_role_policy = data.aws_iam_policy_document.firehose_trust.json
}

locals {
  glue = "arn:aws:glue:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"
}

data "aws_iam_policy_document" "firehose" {
  statement {
    sid = "ReadTheStream"
    actions = [
      "kinesis:DescribeStream",
      "kinesis:GetRecords",
      "kinesis:GetShardIterator",
      "kinesis:ListShards",
    ]
    resources = [aws_kinesis_stream.events.arn]
  }
  statement {
    sid     = "ReadTheSchema"
    actions = ["glue:GetTable", "glue:GetTableVersion", "glue:GetTableVersions"]
    resources = [
      "${local.glue}:catalog",
      "${local.glue}:database/${aws_glue_catalog_database.shop.name}",
      "${local.glue}:table/${aws_glue_catalog_database.shop.name}/*",
    ]
  }
  statement {
    sid       = "FindTheBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [aws_s3_bucket.lake.arn]
  }
  statement {
    sid       = "WriteFiles"
    actions   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.lake.arn}/events/*", "${aws_s3_bucket.lake.arn}/errors/*"]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.firehose.arn}:*"]
  }
}

resource "aws_iam_role_policy" "firehose" {
  name   = "firehose"
  role   = aws_iam_role.firehose.id
  policy = data.aws_iam_policy_document.firehose.json
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  depends_on = [aws_iam_role_policy.firehose]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
