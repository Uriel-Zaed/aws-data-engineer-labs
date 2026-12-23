# A table bucket stores Iceberg tables, not ordinary objects, and AWS maintains them.
# The demo creates the namespace and table itself, because it changes the table's schema.
resource "aws_s3tables_table_bucket" "store" {
  name          = "de-labs-store"
  force_destroy = true # this is a demo: destroy must also remove the tables

  encryption_configuration = {
    sse_algorithm = "AES256" # SSE-S3, at no extra cost
    kms_key_arn   = null
  }

  # Files that no snapshot uses any more are removed after these delays.
  maintenance_configuration = {
    iceberg_unreferenced_file_removal = {
      status = "enabled"
      settings = {
        unreferenced_days = 3
        non_current_days  = 10
      }
    }
  }
}

# An analyst who can read the tables but not change them.
data "aws_iam_policy_document" "analyst_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account_id}:root"] # users here who may call AssumeRole
    }
  }
}

resource "aws_iam_role" "analyst" {
  name_prefix        = "de-labs-tables-analyst-"
  assume_role_policy = data.aws_iam_policy_document.analyst_trust.json
}

# S3 Tables has its own "s3tables" actions; ordinary "s3" permissions do not apply to it.
data "aws_iam_policy_document" "analyst" {
  statement {
    sid = "FindTables"
    actions = [
      "s3tables:GetTableBucket",
      "s3tables:ListNamespaces",
      "s3tables:GetNamespace",
      "s3tables:ListTables",
    ]
    resources = [aws_s3tables_table_bucket.store.arn]
  }
  statement {
    sid = "ReadTables"
    actions = [
      "s3tables:GetTable",
      "s3tables:GetTableMetadataLocation",
      "s3tables:GetTableData",
    ]
    resources = ["${aws_s3tables_table_bucket.store.arn}/table/*"]
  }
}

resource "aws_iam_role_policy" "analyst" {
  name   = "read-tables"
  role   = aws_iam_role.analyst.id
  policy = data.aws_iam_policy_document.analyst.json
}
