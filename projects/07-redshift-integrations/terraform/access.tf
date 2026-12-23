# Three roles with one job each.
data "aws_iam_policy_document" "redshift_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["redshift-serverless.amazonaws.com", "redshift.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# The producer reads one secret. The Redshift guide also allows ListSecrets and GetRandomPassword on
# everything; a schema that names its secret should not need them.
resource "aws_iam_role" "producer" {
  name_prefix        = "de-labs-producer-"
  assume_role_policy = data.aws_iam_policy_document.redshift_trust.json
}

data "aws_iam_policy_document" "producer" {
  statement {
    sid = "ReadThePasswordOfTheReader"
    actions = [
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetResourcePolicy",
      "secretsmanager:GetSecretValue",
      "secretsmanager:ListSecretVersionIds",
    ]
    resources = [aws_secretsmanager_secret.reader.arn]
  }
}

resource "aws_iam_role_policy" "producer" {
  name   = "federated-query"
  role   = aws_iam_role.producer.id
  policy = data.aws_iam_policy_document.producer.json
}

# The consumer calls one function.
resource "aws_iam_role" "consumer" {
  name_prefix        = "de-labs-consumer-"
  assume_role_policy = data.aws_iam_policy_document.redshift_trust.json
}

data "aws_iam_policy_document" "consumer" {
  statement {
    sid       = "CallTheFunction"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.mask_email.arn]
  }
}

resource "aws_iam_role_policy" "consumer" {
  name   = "lambda-udf"
  role   = aws_iam_role.consumer.id
  policy = data.aws_iam_policy_document.consumer.json
}

# The function writes to its own log group.
resource "aws_iam_role" "lambda" {
  name_prefix        = "de-labs-mask-email-"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda.arn}:*"]
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "logs"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# A new role takes a few seconds to be known everywhere in AWS (see project 02).
resource "terraform_data" "wait_for_roles" {
  triggers_replace = [aws_iam_role.producer.arn, aws_iam_role.consumer.arn, aws_iam_role.lambda.arn]
  provisioner "local-exec" {
    command = "sleep 20"
  }
}
