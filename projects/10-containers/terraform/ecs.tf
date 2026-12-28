# With Fargate, a cluster is only a name to group tasks under. It costs nothing.
resource "aws_ecs_cluster" "this" {
  name = "de-labs"
}

# The same container three times. Only the roles differ, to show what each role is for.
locals {
  tasks = {
    normal            = { execution = "execution", job = aws_iam_role.this["job"].arn }
    no-job-role       = { execution = "execution", job = null }
    no-execution-role = { execution = "nothing", job = aws_iam_role.this["job"].arn }
  }
}

resource "aws_ecs_task_definition" "this" {
  for_each                 = local.tasks
  family                   = "de-labs-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256 # a quarter of a processor, the smallest size
  memory                   = 512 # MB
  execution_role_arn       = aws_iam_role.this[each.value.execution].arn
  task_role_arn            = each.value.job
  depends_on               = [aws_iam_role_policy.this, terraform_data.wait_for_roles]

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name      = "job"
    image     = local.image
    essential = true
    environment = [
      { name = "BUCKET", value = aws_s3_bucket.files.id },
      { name = "AWS_DEFAULT_REGION", value = data.aws_region.current.region },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.containers.name
        awslogs-region        = data.aws_region.current.region
        awslogs-stream-prefix = "task"
      }
    }
  }])
}
