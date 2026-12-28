output "bucket" {
  value = aws_s3_bucket.files.id
}

output "function" {
  value = aws_lambda_function.pipeline.function_name
}

output "bench" {
  value = { for name, function in aws_lambda_function.bench : name => function.function_name }
}

output "done_table" {
  value = aws_dynamodb_table.done.name
}

output "failed_queue_url" {
  value = aws_sqs_queue.failed.url
}
