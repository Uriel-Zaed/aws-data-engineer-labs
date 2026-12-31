data "aws_region" "current" {}

resource "aws_kinesis_stream" "stream" {
  for_each         = toset(["orders", "results"])
  name             = "de-labs-flink-${each.key}"
  shard_count      = 1
  retention_period = 24
  stream_mode_details {
    stream_mode = "PROVISIONED"
  }
}

resource "aws_s3_bucket" "code" {
  bucket_prefix = "de-labs-flink-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "code" {
  bucket                  = aws_s3_bucket.code.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "code" {
  bucket = aws_s3_bucket.code.id
  key    = "app.zip"
  source = "${path.module}/../build/app.zip" # package.py makes it
}

# Creating the application costs nothing. The demo starts it, and from then on it costs $0.22 an hour:
# one unit (KPU) for the work and one that AWS always adds to manage it.
#
# AWS remembers the tags of a deleted application for a while, and then refuses a new one with the same
# name. So every deployment gets its own name, with the random ending of the bucket.
resource "aws_kinesisanalyticsv2_application" "orders" {
  name                   = replace(aws_s3_bucket.code.id, "de-labs-flink-", "de-labs-orders-")
  runtime_environment    = "FLINK-2_2"
  service_execution_role = aws_iam_role.flink.arn
  depends_on             = [aws_iam_role_policy.flink, terraform_data.wait_for_roles]

  application_configuration {
    application_code_configuration {
      code_content_type = "ZIPFILE"
      code_content {
        s3_content_location {
          bucket_arn = aws_s3_bucket.code.arn
          file_key   = aws_s3_object.code.key
        }
      }
    }

    environment_properties {
      property_group {
        property_group_id = "kinesis.analytics.flink.run.options" # a fixed name
        property_map = {
          python  = "main.py"
          jarfile = "lib/kinesis.jar"
        }
      }
      property_group {
        property_group_id = "streams" # main.py reads this one
        property_map = {
          orders  = aws_kinesis_stream.stream["orders"].arn
          results = aws_kinesis_stream.stream["results"].arn
          region  = data.aws_region.current.region
        }
      }
    }

    # On a stop, Flink saves what it has counted so far. A start can continue from there.
    application_snapshot_configuration {
      snapshots_enabled = true
    }

    flink_application_configuration {
      # For a crash, Flink also saves its state every minute.
      checkpoint_configuration {
        configuration_type = "DEFAULT"
      }
      monitoring_configuration {
        configuration_type = "CUSTOM"
        log_level          = "INFO"
        metrics_level      = "APPLICATION"
      }
      parallelism_configuration {
        configuration_type   = "CUSTOM"
        parallelism          = 1
        parallelism_per_kpu  = 1
        auto_scaling_enabled = false # keeps the price fixed
      }
    }
  }

  cloudwatch_logging_options {
    log_stream_arn = aws_cloudwatch_log_stream.flink.arn
  }
}

resource "aws_cloudwatch_log_group" "flink" {
  name              = "/aws/kinesis-analytics/de-labs-orders"
  retention_in_days = 1
}

resource "aws_cloudwatch_log_stream" "flink" {
  name           = "flink"
  log_group_name = aws_cloudwatch_log_group.flink.name
}
