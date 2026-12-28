# Four roles. The two that are easy to confuse:
#   execution   used by AWS to START a container: download the image, write the log
#   job         used by OUR CODE inside the container: read and write files
locals {
  roles = {
    build     = "codebuild.amazonaws.com"
    execution = "ecs-tasks.amazonaws.com"
    job       = "ecs-tasks.amazonaws.com"
    nothing   = "ecs-tasks.amazonaws.com" # an execution role that may do nothing, for a test
  }
  policies = {
    build     = data.aws_iam_policy_document.build.json
    execution = data.aws_iam_policy_document.execution.json
    job       = data.aws_iam_policy_document.job.json
  }
}

data "aws_iam_policy_document" "trust" {
  for_each = toset(values(local.roles))
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = [each.key]
    }
  }
}

resource "aws_iam_role" "this" {
  for_each           = local.roles
  name_prefix        = "de-labs-${each.key}-"
  assume_role_policy = data.aws_iam_policy_document.trust[each.value].json
}

resource "aws_iam_role_policy" "this" {
  for_each = local.policies
  name     = each.key
  role     = aws_iam_role.this[each.key].id
  policy   = each.value
}

data "aws_iam_policy_document" "build" {
  statement {
    sid       = "ReadTheSource"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.files.arn}/${local.build_source}"]
  }
  statement {
    sid       = "SignInToTheRegistry"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action cannot be limited to one repository
  }
  statement {
    sid = "PushTheImage"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [aws_ecr_repository.this.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.build.arn}:*"]
  }
}

data "aws_iam_policy_document" "execution" {
  statement {
    sid       = "SignInToTheRegistry"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action cannot be limited to one repository
  }
  statement {
    sid       = "DownloadTheImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.this.arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.containers.arn}:*"]
  }
}

data "aws_iam_policy_document" "job" {
  statement {
    sid       = "ReadIncoming"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.files.arn}/incoming/*", "${aws_s3_bucket.files.arn}/batch/*"]
  }
  statement {
    sid       = "WriteResults"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.files.arn}/curated/*", "${aws_s3_bucket.files.arn}/rejected/*"]
  }
  statement {
    sid       = "RemoveOldRejects"
    actions   = ["s3:DeleteObject"]
    resources = ["${aws_s3_bucket.files.arn}/rejected/*"]
  }
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  triggers_replace = [for role in aws_iam_role.this : role.arn]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
