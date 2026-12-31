# Only an administrator of Lake Formation may do what follows. There is one list of them per account.
# The resource aws_lakeformation_data_lake_settings would replace that list, and on destroy it
# also wipes the defaults of the whole account. This script adds one name, and later removes it.
resource "terraform_data" "admin" {
  input = data.aws_iam_session_context.current.issuer_arn
  provisioner "local-exec" {
    command = "../../../.venv/bin/python ../admin.py add ${self.input}"
  }
  provisioner "local-exec" {
    when    = destroy
    command = "../../../.venv/bin/python ../admin.py remove ${self.input}"
  }
}

# From now on Lake Formation hands out access to these files, using a role that can read them.
# The analysts themselves need no rights in S3.
resource "aws_lakeformation_resource" "lake" {
  arn        = "${aws_s3_bucket.lake.arn}/lake"
  role_arn   = aws_iam_role.reader.arn
  depends_on = [terraform_data.admin, terraform_data.wait_for_roles]
}

# Way 1: a filter on one table, granted by name. The regional analyst gets the rows of one country.
resource "aws_lakeformation_data_cells_filter" "region" {
  table_data {
    name             = "de-labs-region"
    table_catalog_id = data.aws_caller_identity.current.account_id
    database_name    = aws_glue_catalog_database.shop.name
    table_name       = aws_glue_catalog_table.this["customers"].name
    row_filter {
      filter_expression = "country = '${var.region_of_analyst}'"
    }
    # All columns. Without the empty list, the provider fails with "inconsistent result after apply".
    column_wildcard {
      excluded_column_names = []
    }
  }
  depends_on = [terraform_data.admin]
}

resource "aws_lakeformation_permissions" "regional_database" {
  principal   = aws_iam_role.analyst["regional"].arn
  permissions = ["DESCRIBE"]
  database {
    name = aws_glue_catalog_database.shop.name
  }
  depends_on = [terraform_data.admin, terraform_data.wait_for_roles]
}

resource "aws_lakeformation_permissions" "regional_rows" {
  principal   = aws_iam_role.analyst["regional"].arn
  permissions = ["SELECT"]
  data_cells_filter {
    name             = aws_lakeformation_data_cells_filter.region.table_data[0].name
    table_catalog_id = data.aws_caller_identity.current.account_id
    database_name    = aws_glue_catalog_database.shop.name
    table_name       = aws_glue_catalog_table.this["customers"].name
  }
  depends_on = [terraform_data.admin, terraform_data.wait_for_roles]
}

# Way 2: labels. The database is public, so everything in it is too, except where a label says
# otherwise. The marketing analyst may read whatever is public. No table is named in the grant.
resource "aws_lakeformation_lf_tag" "sensitivity" {
  key        = "de-labs-sensitivity"
  values     = ["public", "personal"]
  depends_on = [terraform_data.admin]
}

resource "aws_lakeformation_resource_lf_tags" "database" {
  database {
    name = aws_glue_catalog_database.shop.name
  }
  lf_tag {
    key   = aws_lakeformation_lf_tag.sensitivity.key
    value = "public"
  }
  depends_on = [terraform_data.admin, aws_glue_catalog_table.this]
}

resource "aws_lakeformation_resource_lf_tags" "email" {
  table_with_columns {
    database_name = aws_glue_catalog_database.shop.name
    name          = aws_glue_catalog_table.this["customers"].name
    column_names  = ["email"]
  }
  lf_tag {
    key   = aws_lakeformation_lf_tag.sensitivity.key
    value = "personal"
  }
  depends_on = [aws_lakeformation_resource_lf_tags.database]
}

resource "aws_lakeformation_permissions" "marketing" {
  for_each    = { DATABASE = ["DESCRIBE"], TABLE = ["DESCRIBE", "SELECT"] }
  principal   = aws_iam_role.analyst["marketing"].arn
  permissions = each.value
  lf_tag_policy {
    resource_type = each.key
    expression {
      key    = aws_lakeformation_lf_tag.sensitivity.key
      values = ["public"]
    }
  }
  depends_on = [terraform_data.admin, terraform_data.wait_for_roles]
}
