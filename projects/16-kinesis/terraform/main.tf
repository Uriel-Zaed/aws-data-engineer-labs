data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# Two shards cost $0.03 an hour, also when nobody uses them. In the mode ON_DEMAND AWS adds shards
# by itself, but even then one busy key can overload the shard it belongs to.
resource "aws_kinesis_stream" "events" {
  name             = "de-labs-events"
  shard_count      = 2
  retention_period = 24 # hours, the minimum. Up to a year is possible, for a price
  stream_mode_details {
    stream_mode = "PROVISIONED"
  }
  lifecycle {
    ignore_changes = [shard_count] # the demo splits a shard
  }
}

resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-kinesis-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Firehose needs a table definition to write Parquet: JSON does not say what type a column has.
resource "aws_glue_catalog_database" "shop" {
  name = "de_labs_kinesis"
}

resource "aws_glue_catalog_table" "events" {
  name          = "events"
  database_name = aws_glue_catalog_database.shop.name
  table_type    = "EXTERNAL_TABLE"
  parameters    = { "EXTERNAL" = "TRUE", "classification" = "parquet" }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.id}/events/"
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
    }
    dynamic "columns" {
      for_each = [["event_id", "string"], ["customer_id", "string"], ["number", "int"]]
      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}
