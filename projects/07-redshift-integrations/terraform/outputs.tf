output "warehouses" {
  value = {
    for name, group in aws_redshiftserverless_workgroup.this : name => {
      workgroup    = group.workgroup_name
      database     = aws_redshiftserverless_namespace.this[name].db_name
      secret_arn   = aws_redshiftserverless_namespace.this[name].admin_password_secret_arn
      namespace_id = aws_redshiftserverless_namespace.this[name].namespace_id
      role_arn     = local.warehouses[name].role
    }
  }
  # No queries before the limits, the permissions and the network path exist.
  depends_on = [
    aws_redshiftserverless_usage_limit.compute,
    aws_iam_role_policy.producer,
    aws_iam_role_policy.consumer,
    aws_vpc_security_group_egress_rule.warehouse,
    aws_vpc_security_group_ingress_rule.from_warehouse,
    aws_vpc_endpoint.secrets,
  ]
}

output "aurora" {
  value = {
    cluster_arn       = aws_rds_cluster.shop.arn
    host              = aws_rds_cluster.shop.endpoint
    database          = aws_rds_cluster.shop.database_name
    admin_secret_arn  = aws_rds_cluster.shop.master_user_secret[0].secret_arn
    reader_secret_arn = aws_secretsmanager_secret_version.reader.secret_id
  }
  depends_on = [aws_rds_cluster_instance.writer]
}

output "vpc_id" {
  value = aws_vpc.this.id
}

output "security_groups" {
  value = {
    warehouse = aws_security_group.warehouse.id
    database  = aws_security_group.database.id
  }
}

output "lambda" {
  value = {
    name      = aws_lambda_function.mask_email.function_name
    log_group = aws_cloudwatch_log_group.lambda.name
  }
}
