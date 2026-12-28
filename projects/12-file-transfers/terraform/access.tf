locals {
  landing = aws_s3_bucket.this["landing"].arn
  lake    = aws_s3_bucket.this["lake"].arn

  # One role for each partner, one to write the log, and one for each side of the copy.
  roles = merge(
    { for partner in local.partners : partner => "transfer.amazonaws.com" },
    {
      log     = "transfer.amazonaws.com"
      landing = "datasync.amazonaws.com"
      lake    = "datasync.amazonaws.com"
    },
  )
  policies = merge(
    { for partner in local.partners : partner => data.aws_iam_policy_document.partner[partner].json },
    {
      log     = data.aws_iam_policy_document.log.json
      landing = data.aws_iam_policy_document.landing.json
      lake    = data.aws_iam_policy_document.lake.json
    },
  )
}

data "aws_iam_policy_document" "trust" {
  for_each = toset(values(local.roles))
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = [each.key]
    }
    # The service may only use the role for our own account.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "this" {
  for_each           = local.roles
  name_prefix        = "de-labs-transfer-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.trust[each.value].json
}

resource "aws_iam_role_policy" "this" {
  for_each = local.roles
  name     = each.key
  role     = aws_iam_role.this[each.key].id
  policy   = local.policies[each.key]
}

# The folder that a partner sees is only a view. This is the lock: even without the view, the role
# reaches nothing but that folder. What was delivered cannot be deleted. The exception are unfinished
# files, because S3 cannot rename: the service copies the object and deletes the old one.
data "aws_iam_policy_document" "partner" {
  for_each = local.partners
  statement {
    sid       = "ListOwnFolder"
    actions   = ["s3:ListBucket"]
    resources = [local.landing]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["partners/${each.key}", "partners/${each.key}/*"]
    }
  }
  statement {
    sid       = "FindTheBucket"
    actions   = ["s3:GetBucketLocation"]
    resources = [local.landing]
  }
  statement {
    sid       = "ReadAndWriteOwnFiles"
    actions   = ["s3:GetObject", "s3:GetObjectTagging", "s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${local.landing}/partners/${each.key}/*"]
  }
  statement {
    sid       = "FinishAnUpload"
    actions   = ["s3:DeleteObject"]
    resources = ["${local.landing}/partners/${each.key}/*.part"]
  }
}

data "aws_iam_policy_document" "log" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:DescribeLogStreams", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:log-group:/aws/transfer/*"]
  }
}

# DataSync may read the first bucket and change the second, never the other way round.
data "aws_iam_policy_document" "landing" {
  statement {
    sid       = "ListTheBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [local.landing]
  }
  statement {
    sid       = "ReadFiles"
    actions   = ["s3:GetObject", "s3:GetObjectTagging", "s3:ListMultipartUploadParts"]
    resources = ["${local.landing}/*"]
  }
}

data "aws_iam_policy_document" "lake" {
  statement {
    sid       = "ListTheBucket"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
    resources = [local.lake]
  }
  statement {
    sid = "ChangeFiles"
    actions = [
      "s3:AbortMultipartUpload",
      "s3:DeleteObject",
      "s3:GetObject",
      "s3:GetObjectTagging",
      "s3:ListMultipartUploadParts",
      "s3:PutObject",
      "s3:PutObjectTagging",
    ]
    resources = ["${local.lake}/*"]
  }
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  depends_on = [aws_iam_role_policy.this]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
