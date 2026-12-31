output "application" {
  value = aws_kinesisanalyticsv2_application.orders.name
}

output "orders" {
  value = aws_kinesis_stream.stream["orders"].name
}

output "results" {
  value = aws_kinesis_stream.stream["results"].name
}

output "log_group" {
  value = aws_cloudwatch_log_group.flink.name
}
