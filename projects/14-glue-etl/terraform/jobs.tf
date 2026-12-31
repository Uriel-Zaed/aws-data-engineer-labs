locals {
  jobs    = "${path.module}/../jobs"
  scripts = ["clean.py", "publish.py", "orders.py"]
}

resource "aws_s3_object" "script" {
  for_each    = toset(local.scripts)
  bucket      = aws_s3_bucket.lake.id
  key         = "scripts/${each.key}"
  source      = "${local.jobs}/${each.key}"
  source_hash = filemd5("${local.jobs}/${each.key}")
}

resource "aws_glue_job" "this" {
  for_each          = toset(["clean", "publish"])
  name              = "de-labs-${each.key}"
  role_arn          = aws_iam_role.job.arn
  glue_version      = "6.0" # Spark 4.1 and Python 3.13
  worker_type       = "G.1X"
  number_of_workers = 2  # the minimum: one plans the work, one does it
  timeout           = 10 # minutes. The default is 8 hours, which would cost $5 here
  max_retries       = 0
  execution_class   = "STANDARD" # FLEX costs a third less, but may have to wait for a machine
  depends_on        = [aws_cloudwatch_log_group.jobs, aws_iam_role_policy.job, terraform_data.wait_for_roles]

  command {
    name            = "glueetl" # Spark. "pythonshell" is for small scripts without it
    python_version  = "3"
    script_location = "s3://${aws_s3_bucket.lake.id}/${aws_s3_object.script["${each.key}.py"].key}"
  }

  # Two runs at once would confuse the bookmark.
  execution_property {
    max_concurrent_runs = 1
  }

  default_arguments = merge(
    {
      "--bucket"         = aws_s3_bucket.lake.id
      "--extra-py-files" = "s3://${aws_s3_bucket.lake.id}/${aws_s3_object.script["orders.py"].key}"
      "--TempDir"        = "s3://${aws_s3_bucket.lake.id}/temp/"
      # Only the first job reads raw files, so only that one has to remember them.
      "--job-bookmark-option" = each.key == "clean" ? "job-bookmark-enable" : "job-bookmark-disable"
    },
    each.key == "publish" ? { "--database" = aws_glue_catalog_database.shop.name } : {},
  )
}

# The workflow starts the first job, and the second one only if the first succeeded.
resource "aws_glue_workflow" "orders" {
  name                = "de-labs-orders"
  max_concurrent_runs = 1
}

resource "aws_glue_trigger" "start" {
  name          = "de-labs-start"
  type          = "ON_DEMAND" # the others are SCHEDULED, CONDITIONAL and EVENT
  enabled       = false       # otherwise Terraform starts the workflow when it creates this
  workflow_name = aws_glue_workflow.orders.name
  actions {
    job_name = aws_glue_job.this["clean"].name
  }
}

resource "aws_glue_trigger" "then" {
  name              = "de-labs-then"
  type              = "CONDITIONAL"
  start_on_creation = true # without this it would exist and never fire
  workflow_name     = aws_glue_workflow.orders.name
  predicate {
    conditions {
      job_name = aws_glue_job.this["clean"].name
      state    = "SUCCEEDED"
    }
  }
  actions {
    job_name = aws_glue_job.this["publish"].name
  }
}
