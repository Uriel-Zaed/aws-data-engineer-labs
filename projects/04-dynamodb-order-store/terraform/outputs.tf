output "table_name" {
  value = aws_dynamodb_table.orders.name
}

output "tiny_table_name" {
  value = aws_dynamodb_table.tiny.name
}

output "stream_arn" {
  value = aws_dynamodb_table.orders.stream_arn
}

output "shopper_role_arn" {
  value = aws_iam_role.shopper.arn
}
