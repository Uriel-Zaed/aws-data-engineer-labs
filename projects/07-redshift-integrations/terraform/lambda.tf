# Lambda wants a zip. The usual archive provider would be a second provider to download and lock for
# a single file, so Python's own zipfile module does it during apply. .terraform/ is not in git.
locals {
  handler_file = "${path.module}/../mask_email.py"
  package      = "${path.module}/.terraform/mask_email.zip"
}

resource "terraform_data" "package" {
  triggers_replace = filesha256(local.handler_file)
  provisioner "local-exec" {
    command = "python3 -m zipfile -c '${local.package}' '${local.handler_file}'"
  }
}

# Not in the VPC: it needs nothing there, and its network interfaces would delay the destroy.
resource "aws_lambda_function" "mask_email" {
  function_name    = "de-labs-integrations-mask-email"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "mask_email.handler"
  filename         = local.package
  source_code_hash = filebase64sha256(local.handler_file) # of the source: the zip has timestamps
  memory_size      = 128
  timeout          = 10
  depends_on       = [terraform_data.package, aws_iam_role_policy.lambda, terraform_data.wait_for_roles]
}

# Lambda would create this group by itself, without an expiry date, and destroy would leave it.
# The function's role may not create groups, so a late log line cannot bring it back either.
resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/de-labs-integrations-mask-email"
  retention_in_days = 1
}
