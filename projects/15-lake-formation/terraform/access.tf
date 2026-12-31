locals {
  account  = data.aws_caller_identity.current.account_id
  glue     = "arn:aws:glue:${data.aws_region.current.region}:${local.account}"
  analysts = toset(["regional", "marketing"])
}

# Lake Formation reads the files with this role.
data "aws_iam_policy_document" "reader_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:SetContext"]
    principals {
      type        = "Service"
      identifiers = ["lakeformation.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "reader" {
  name_prefix        = "de-labs-lf-reader-"
  assume_role_policy = data.aws_iam_policy_document.reader_trust.json
}

data "aws_iam_policy_document" "reader" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.lake.arn}/lake/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
  }
}

resource "aws_iam_role_policy" "reader" {
  name   = "reader"
  role   = aws_iam_role.reader.id
  policy = data.aws_iam_policy_document.reader.json
}

data "aws_iam_policy_document" "analyst_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account}:root"]
    }
  }
}

# Two analysts with the same rights in IAM. What differs is only what Lake Formation grants them.
resource "aws_iam_role" "analyst" {
  for_each           = local.analysts
  name_prefix        = "de-labs-lf-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.analyst_trust.json
}

data "aws_iam_policy_document" "analyst" {
  for_each = local.analysts
  statement {
    sid = "QueryInOwnWorkgroup"
    actions = [
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:StartQueryExecution",
      "athena:StopQueryExecution",
    ]
    resources = [aws_athena_workgroup.analyst[each.key].arn]
  }
  statement {
    sid     = "ReadTableDefinitions"
    actions = ["glue:GetDatabase", "glue:GetPartitions", "glue:GetTable", "glue:GetTables"]
    resources = [
      "${local.glue}:catalog",
      "${local.glue}:database/${aws_glue_catalog_database.shop.name}",
      "${local.glue}:table/${aws_glue_catalog_database.shop.name}/*",
    ]
  }
  statement {
    sid       = "AskLakeFormationForAccess"
    actions   = ["lakeformation:GetDataAccess"]
    resources = ["*"] # AWS supports nothing else here
  }
  statement {
    sid       = "FindTheBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket"]
    resources = [aws_s3_bucket.lake.arn]
  }
  # Lake Formation does not protect the results of queries, so each analyst has a folder.
  statement {
    sid       = "WriteAndReadOwnResults"
    actions   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.lake.arn}/results/${each.key}/*"]
  }
}

resource "aws_iam_role_policy" "analyst" {
  for_each = local.analysts
  name     = "analyst"
  role     = aws_iam_role.analyst[each.key].id
  policy   = data.aws_iam_policy_document.analyst[each.key].json
}

resource "aws_athena_workgroup" "analyst" {
  for_each      = local.analysts
  name          = "de-labs-lf-${each.key}"
  force_destroy = true
  configuration {
    enforce_workgroup_configuration = true # nobody can send results elsewhere
    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.id}/results/${each.key}/"
    }
  }
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  depends_on = [aws_iam_role_policy.reader, aws_iam_role_policy.analyst]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
