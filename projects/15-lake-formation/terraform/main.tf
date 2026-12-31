data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# Who runs Terraform. For somebody signed in with a role, this is the role behind the session.
data "aws_iam_session_context" "current" {
  arn = data.aws_caller_identity.current.arn
}

resource "aws_s3_bucket" "lake" {
  bucket_prefix = "de-labs-lakeformation-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_glue_catalog_database" "shop" {
  name = "de_labs_lakeformation"
}

locals {
  tables = {
    customers = [["customer_id", "bigint"], ["email", "string"], ["country", "string"]]
    products  = [["product_id", "bigint"], ["sku", "string"], ["category", "string"], ["price_cents", "bigint"]]
  }
}

resource "aws_glue_catalog_table" "this" {
  for_each      = local.tables
  name          = each.key
  database_name = aws_glue_catalog_database.shop.name
  table_type    = "EXTERNAL_TABLE"
  parameters    = { "EXTERNAL" = "TRUE", "classification" = "parquet" }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.id}/lake/${each.key}/"
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
    }
    dynamic "columns" {
      for_each = each.value
      content {
        name = columns.value[0]
        type = columns.value[1]
      }
    }
  }
}
