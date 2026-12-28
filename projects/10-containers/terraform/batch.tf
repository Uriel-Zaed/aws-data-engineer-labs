# Batch puts jobs in a queue and starts containers for them, here on spare capacity (Spot).
resource "aws_batch_compute_environment" "spot" {
  name  = "de-labs-spot"
  type  = "MANAGED"
  state = "ENABLED"

  compute_resources {
    type               = "FARGATE_SPOT"
    max_vcpus          = 4 # 16 of our jobs at the same time, and a limit on the cost
    subnets            = data.aws_subnets.default.ids
    security_group_ids = [aws_security_group.containers.id]
  }
}

resource "aws_batch_job_queue" "this" {
  name     = "de-labs"
  state    = "ENABLED"
  priority = 1

  compute_environment_order {
    order               = 1
    compute_environment = aws_batch_compute_environment.spot.arn
  }
}

resource "aws_batch_job_definition" "clean_orders" {
  name                  = "de-labs-clean-orders"
  type                  = "container"
  platform_capabilities = ["FARGATE"]
  depends_on            = [aws_iam_role_policy.this, terraform_data.wait_for_roles]

  timeout {
    attempt_duration_seconds = 300
  }

  # Three attempts, because Spot capacity can be taken back at any time. But a file that can never
  # work is not worth a second one. Whatever matches no rule is tried again.
  retry_strategy {
    attempts = 3
    evaluate_on_exit {
      on_exit_code = "65"
      action       = "exit"
    }
  }

  container_properties = jsonencode({
    image            = local.image
    command          = ["--help"] # every job brings its own
    executionRoleArn = aws_iam_role.this["execution"].arn
    jobRoleArn       = aws_iam_role.this["job"].arn
    resourceRequirements = [
      { type = "VCPU", value = "0.25" },
      { type = "MEMORY", value = "512" },
    ]
    environment = [
      { name = "BUCKET", value = aws_s3_bucket.files.id },
      { name = "AWS_DEFAULT_REGION", value = data.aws_region.current.region },
    ]
    networkConfiguration = { assignPublicIp = "ENABLED" }
    runtimePlatform      = { operatingSystemFamily = "LINUX", cpuArchitecture = "X86_64" }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.containers.name
        awslogs-region        = data.aws_region.current.region
        awslogs-stream-prefix = "batch"
      }
    }
  })
}
