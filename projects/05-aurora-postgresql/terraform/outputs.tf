output "cluster_id" {
  value = aws_rds_cluster.shop.cluster_identifier
}

output "cluster_arn" {
  value = aws_rds_cluster.shop.arn
}

# Where the password is, not the password itself.
output "secret_arn" {
  value = aws_rds_cluster.shop.master_user_secret[0].secret_arn
}

output "database_name" {
  value = aws_rds_cluster.shop.database_name
}

output "vpc_id" {
  value = aws_vpc.this.id
}

# The demo needs a running instance, so this output waits for it.
output "instance_id" {
  value = aws_rds_cluster_instance.writer.identifier
}
