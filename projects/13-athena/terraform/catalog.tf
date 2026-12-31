# The Glue Data Catalog only knows where files are and what their columns mean. The data stays in S3.
resource "aws_glue_catalog_database" "shop" {
  name = "de_labs_athena"
}

# Way 1: a crawler looks at the files and writes the table definition, "clicks", with its partitions.
# It knows only what it saw last time. The demo starts it.
resource "aws_glue_crawler" "clicks" {
  name          = "de-labs-athena"
  database_name = aws_glue_catalog_database.shop.name
  role          = aws_iam_role.crawler.arn
  depends_on    = [aws_cloudwatch_log_group.crawler, terraform_data.wait_for_roles]

  s3_target {
    path = "s3://${aws_s3_bucket.lake.id}/raw/clicks/"
  }
  schema_change_policy {
    update_behavior = "UPDATE_IN_DATABASE"
    delete_behavior = "LOG"
  }
}

# Crawlers write to a group with this name, shared by all crawlers of the account.
resource "aws_cloudwatch_log_group" "crawler" {
  name              = "/aws-glue/crawlers"
  retention_in_days = 1
}

# Way 2: we write the definition. With partition projection Athena calculates which folders exist,
# so a new month needs neither a crawler nor a command.
resource "aws_glue_catalog_table" "projected" {
  name          = "clicks_projected"
  database_name = aws_glue_catalog_database.shop.name
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "EXTERNAL"                       = "TRUE"
    "classification"                 = "csv"
    "skip.header.line.count"         = "1"
    "projection.enabled"             = "true"
    "projection.month.type"          = "date"
    "projection.month.format"        = "yyyy-MM"
    "projection.month.range"         = "2026-01,2026-12" # or "2026-01,NOW" for data that goes on
    "projection.month.interval"      = "1"
    "projection.month.interval.unit" = "MONTHS"
    "storage.location.template"      = "s3://${aws_s3_bucket.lake.id}/raw/clicks/month=$${month}/"
  }

  partition_keys {
    name = "month"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.id}/raw/clicks/"
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe"
      parameters            = { "field.delim" = "," }
    }

    dynamic "columns" {
      for_each = [
        ["click_id", "int"],
        ["clicked_at", "timestamp"],
        ["customer_id", "int"],
        ["product_id", "int"],
        ["event", "string"],
      ]
      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}
