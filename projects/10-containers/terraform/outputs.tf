output "bucket" {
  value = aws_s3_bucket.files.id
}

output "image" {
  value = local.image
}

output "build_project" {
  value = aws_codebuild_project.image.name
}

output "build_source" {
  value = local.build_source
}

output "cluster" {
  value = aws_ecs_cluster.this.name
}

output "tasks" {
  value = { for name, task in aws_ecs_task_definition.this : name => task.arn }
}

output "subnets" {
  value = data.aws_subnets.default.ids
}

output "security_group" {
  value = aws_security_group.containers.id
}

output "job_queue" {
  value = aws_batch_job_queue.this.name
}

output "job_definition" {
  value = aws_batch_job_definition.clean_orders.arn
}

output "log_group" {
  value = aws_cloudwatch_log_group.containers.name
}
