data "aws_iam_policy_document" "trust" {
  for_each = {
    dms      = "dms.amazonaws.com"
    regional = "dms.${data.aws_region.current.region}.amazonaws.com" # reads secrets under this name
  }
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = [each.value]
    }
  }
}

# DMS looks for these two roles by their exact names, one pair for the whole account. The console
# creates them unasked, and Terraform and the API do not.
resource "aws_iam_role" "service" {
  for_each = {
    dms-vpc-role             = "AmazonDMSVPCManagementRole"
    dms-cloudwatch-logs-role = "AmazonDMSCloudWatchLogsRole"
  }
  name               = each.key
  description        = each.value
  assume_role_policy = data.aws_iam_policy_document.trust["dms"].json
}

resource "aws_iam_role_policy_attachment" "service" {
  for_each   = aws_iam_role.service
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/${each.value.description}"
}

# What our two endpoints may do: write to the bucket, and read the password.
resource "aws_iam_role" "endpoint" {
  for_each           = { target = "dms", source = "regional" }
  name_prefix        = "de-labs-migration-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.trust[each.value].json
}

resource "aws_iam_role_policy" "endpoint" {
  for_each = {
    target = data.aws_iam_policy_document.target.json
    source = data.aws_iam_policy_document.source.json
  }
  name   = each.key
  role   = aws_iam_role.endpoint[each.key].id
  policy = each.value
}

data "aws_iam_policy_document" "target" {
  statement {
    sid       = "WriteFiles"
    actions   = ["s3:PutObject", "s3:DeleteObject", "s3:PutObjectTagging"]
    resources = ["${aws_s3_bucket.lake.arn}/*"]
  }
  statement {
    sid       = "ListTheBucket"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.lake.arn]
  }
}

data "aws_iam_policy_document" "source" {
  statement {
    sid       = "ReadThePassword"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.dms.arn]
  }
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  depends_on = [aws_iam_role_policy_attachment.service, aws_iam_role_policy.endpoint]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
