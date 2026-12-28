# Two warehouses. The producer owns the sales and reads Aurora; the consumer has no data of its own,
# reads what the producer shares, and calls the Lambda function.
locals {
  warehouses = {
    producer = {
      role   = aws_iam_role.producer.arn
      group  = aws_security_group.warehouse.id
      routed = true # its connections start in our subnets, so they can reach the private Aurora
    }
    consumer = {
      role   = aws_iam_role.consumer.arn
      group  = aws_security_group.closed.id
      routed = false # reaches Lambda through the network of AWS, without another paid endpoint
    }
  }
}

resource "aws_redshiftserverless_namespace" "this" {
  for_each              = local.warehouses
  namespace_name        = "de-labs-integrations-${each.key}"
  db_name               = "shop"
  admin_username        = "labadmin"
  manage_admin_password = true # Secrets Manager holds the password and is cleaned up with the namespace
  iam_roles             = [each.value.role]
  # Both use the default encryption: data sharing needs the same on both sides. No log exports,
  # because their log groups would be left behind.
  depends_on = [terraform_data.wait_for_roles]
}

# Not one resource with for_each: AWS refuses to create two workgroups in the same subnets at once.
# The consumer therefore waits for the producer.
resource "aws_redshiftserverless_workgroup" "producer" {
  workgroup_name       = "de-labs-integrations-producer"
  namespace_name       = aws_redshiftserverless_namespace.this["producer"].namespace_name
  base_capacity        = 4 # RPU, the smallest size
  max_capacity         = 4 # never scale up
  publicly_accessible  = false
  enhanced_vpc_routing = local.warehouses.producer.routed
  subnet_ids           = aws_subnet.private[*].id
  security_group_ids   = [local.warehouses.producer.group]

  config_parameter {
    parameter_key   = "max_query_execution_time"
    parameter_value = "300" # seconds; stops a runaway query
  }
}

resource "aws_redshiftserverless_workgroup" "consumer" {
  workgroup_name       = "de-labs-integrations-consumer"
  namespace_name       = aws_redshiftserverless_namespace.this["consumer"].namespace_name
  base_capacity        = 4 # RPU, the smallest size
  max_capacity         = 4 # never scale up
  publicly_accessible  = false
  enhanced_vpc_routing = local.warehouses.consumer.routed
  subnet_ids           = aws_subnet.private[*].id
  security_group_ids   = [local.warehouses.consumer.group]

  config_parameter {
    parameter_key   = "max_query_execution_time"
    parameter_value = "300" # seconds; stops a runaway query
  }
  depends_on = [aws_redshiftserverless_workgroup.producer]
}

locals {
  workgroups = {
    producer = aws_redshiftserverless_workgroup.producer
    consumer = aws_redshiftserverless_workgroup.consumer
  }
}

# The last line of defence: after 2 RPU-hours ($0.75) a workgroup refuses queries.
resource "aws_redshiftserverless_usage_limit" "compute" {
  for_each      = local.workgroups
  resource_arn  = each.value.arn
  usage_type    = "serverless-compute"
  amount        = 2
  period        = "monthly"
  breach_action = "deactivate"
}
