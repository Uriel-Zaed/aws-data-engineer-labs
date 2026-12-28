# The registry for the image, and CodeBuild to make it. No Docker is needed on this computer.
locals {
  container = "${path.module}/../container"
  context = {
    "clean_orders.py"  = "${path.module}/../../09-lambda-file-pipeline/functions/clean_orders.py"
    "Dockerfile"       = "${local.container}/Dockerfile"
    "buildspec.yml"    = "${local.container}/buildspec.yml"
    "job.py"           = "${local.container}/job.py"
    "requirements.txt" = "${local.container}/requirements.txt"
  }
  # The same content always gets the same tag, and new content a new one. "latest" would not say
  # which code is running.
  tag          = substr(sha256(join("", [for name in sort(keys(local.context)) : filesha256(local.context[name])])), 0, 12)
  image        = "${aws_ecr_repository.this.repository_url}:${local.tag}"
  build_source = "build/context.zip" # uploaded by the demo
}

resource "aws_ecr_repository" "this" {
  name                 = "de-labs/clean-orders"
  image_tag_mutability = "IMMUTABLE" # a tag can never point to something else later
  force_delete         = true        # destroy must also remove the images

  image_scanning_configuration {
    scan_on_push = true # looks for known vulnerabilities, free of charge
  }
}

resource "aws_cloudwatch_log_group" "build" {
  name              = "/aws/codebuild/de-labs-clean-orders"
  retention_in_days = 1
}

resource "aws_codebuild_project" "image" {
  name          = "de-labs-clean-orders"
  service_role  = aws_iam_role.this["build"].arn
  build_timeout = 10 # minutes
  depends_on    = [aws_iam_role_policy.this, terraform_data.wait_for_roles]

  source {
    type     = "S3"
    location = "${aws_s3_bucket.files.id}/${local.build_source}"
  }

  artifacts {
    type = "NO_ARTIFACTS"
  }

  environment {
    type            = "LINUX_CONTAINER"
    compute_type    = "BUILD_GENERAL1_SMALL"
    image           = "aws/codebuild/amazonlinux-x86_64-standard:6.0"
    privileged_mode = true # needed to run Docker inside the build

    environment_variable {
      name  = "IMAGE"
      value = local.image
    }
  }

  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.build.name
    }
  }
}
