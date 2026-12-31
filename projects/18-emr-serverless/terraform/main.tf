data "aws_caller_identity" "current" {}

# The application is only a frame: without jobs it costs nothing. A job brings its own workers, and
# they are paid by the second, at least one minute each.
resource "aws_emrserverless_application" "spark" {
  name          = "de-labs-spark"
  release_label = "emr-spark-8.2.0" # Spark 4.1
  type          = "SPARK"
  architecture  = "ARM64" # 20% cheaper than X86_64

  # A job cannot get more than this, whatever it asks for
  maximum_capacity {
    cpu    = "14 vCPU"
    memory = "60 GB"
    disk   = "100 GB"
  }

  auto_start_configuration {
    enabled = true
  }
  auto_stop_configuration {
    enabled              = true
    idle_timeout_minutes = 1
  }

  monitoring_configuration {
    managed_persistence_monitoring_configuration {
      enabled = false # it would keep the logs for 30 days, also after a destroy
    }
    s3_monitoring_configuration {
      log_uri = "s3://${aws_s3_bucket.data.id}/logs/"
    }
  }
}

resource "aws_s3_bucket" "data" {
  bucket_prefix = "de-labs-emr-"
  force_destroy = true # this is a demo: destroy must also remove the objects
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "job" {
  bucket = aws_s3_bucket.data.id
  key    = "job/skew.py"
  source = "${path.module}/../job/skew.py"
  etag   = filemd5("${path.module}/../job/skew.py")
}

# The role of the job, not of the application: two jobs can have different rights.
data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["emr-serverless.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "job" {
  name_prefix        = "de-labs-emr-"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

data "aws_iam_policy_document" "job" {
  statement {
    sid       = "FindFiles"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.data.arn]
  }
  statement {
    sid       = "ReadCodeAndInput"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.data.arn}/job/*", "${aws_s3_bucket.data.arn}/input/*"]
  }
  statement {
    sid       = "WriteReportAndLogs"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.data.arn}/output/*", "${aws_s3_bucket.data.arn}/logs/*"]
  }
}

resource "aws_iam_role_policy" "job" {
  role   = aws_iam_role.job.id
  policy = data.aws_iam_policy_document.job.json
}

# A new role takes some seconds until every AWS service knows it.
resource "terraform_data" "wait_for_roles" {
  triggers_replace = aws_iam_role_policy.job.id
  provisioner "local-exec" {
    command = "sleep 20"
  }
}

# AWS does not delete an application that is running, and Terraform does not stop it first.
resource "terraform_data" "stop" {
  input = aws_emrserverless_application.spark.id
  provisioner "local-exec" {
    when    = destroy
    command = "${path.module}/../stop.sh ${self.input}"
  }
}
