locals {
  code_dir = "${path.module}/../functions"
  sources  = [for name in ["bench.py", "clean_orders.py", "pipeline.py"] : "${local.code_dir}/${name}"]
  package  = "${path.module}/.terraform/pipeline.zip"
  # Of the sources and not of the zip, which contains timestamps
  code_hash = base64sha256(join("", [for file in local.sources : filesha256(file)]))

  # pandas and pyarrow, packed as a layer by AWS. 336392948345 is the account that publishes it:
  # https://aws-sdk-pandas.readthedocs.io/en/stable/layers.html
  parquet_layer = "arn:aws:lambda:us-east-1:336392948345:layer:AWSSDKPandas-Python313-Arm64:18"

  # Lambda gives processor time in proportion to memory: 1,769 MB is one whole processor.
  bench = {
    small   = { memory = 512, timeout = 30 }
    large   = { memory = 1769, timeout = 30 }
    hurried = { memory = 512, timeout = 1 }
  }
}

# Python's zipfile saves downloading a second provider for this. .terraform/ is not in git.
resource "terraform_data" "package" {
  triggers_replace = local.code_hash
  provisioner "local-exec" {
    command = "python3 -m zipfile -c '${local.package}' ${join(" ", [for file in local.sources : "'${file}'"])}"
  }
}

resource "aws_lambda_function" "pipeline" {
  function_name    = "de-labs-pipeline"
  role             = aws_iam_role.this["pipeline"].arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "pipeline.handler"
  filename         = local.package
  source_code_hash = local.code_hash
  layers           = [local.parquet_layer]
  memory_size      = 512
  timeout          = 60

  environment {
    variables = { DONE_TABLE = aws_dynamodb_table.done.name }
  }

  depends_on = [
    terraform_data.package,
    terraform_data.wait_for_roles,
    aws_iam_role_policy.pipeline,
    aws_cloudwatch_log_group.this,
  ]
}

# S3 does not wait for an answer, so Lambda is the one that repeats a failed run: after 1 minute and
# again after 2 more. Three attempts in total is the default, written down here to be visible.
resource "aws_lambda_function_event_invoke_config" "pipeline" {
  function_name          = aws_lambda_function.pipeline.function_name
  maximum_retry_attempts = 2

  destination_config {
    on_failure {
      destination = aws_sqs_queue.failed.arn
    }
  }
}

resource "aws_lambda_permission" "s3" {
  statement_id   = "OnlyFromOurBucket"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.pipeline.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.files.arn
  source_account = data.aws_caller_identity.current.account_id
}

# One calculation, three times: with little memory, with much, and with too little time.
resource "aws_lambda_function" "bench" {
  for_each         = local.bench
  function_name    = "de-labs-bench-${each.key}"
  role             = aws_iam_role.this["bench"].arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "bench.handler"
  filename         = local.package
  source_code_hash = local.code_hash
  memory_size      = each.value.memory
  timeout          = each.value.timeout

  depends_on = [
    terraform_data.package,
    terraform_data.wait_for_roles,
    aws_iam_role_policy.bench,
    aws_cloudwatch_log_group.this,
  ]
}

# Lambda would create these by itself, without an expiry date, and destroy would leave them.
# The roles may not create groups, so a late log line cannot bring one back either.
resource "aws_cloudwatch_log_group" "this" {
  for_each          = toset(concat(["de-labs-pipeline"], [for name, _ in local.bench : "de-labs-bench-${name}"]))
  name              = "/aws/lambda/${each.key}"
  retention_in_days = 1
}
