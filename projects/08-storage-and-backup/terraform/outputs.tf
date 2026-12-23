output "server_a" {
  value = aws_instance.server["a"].id
}

output "server_b" {
  value = aws_instance.server["b"].id
}

output "zone_b" {
  value = local.servers.b
}

output "volume_id" {
  # From the attachment, so that the disk is attached before the demo can use it.
  value = aws_volume_attachment.data.volume_id
}

output "volume_arn" {
  value = aws_ebs_volume.data.arn
}

output "file_system_id" {
  value = aws_efs_file_system.shared.id
}

output "file_system_arn" {
  value = aws_efs_file_system.shared.arn
}

output "table_name" {
  value = aws_dynamodb_table.orders.name
}

output "table_arn" {
  value = aws_dynamodb_table.orders.arn
}

output "vault_name" {
  value = aws_backup_vault.this.name
}

output "backup_plan_id" {
  value = aws_backup_plan.daily.id
}

output "backup_selection_id" {
  value = aws_backup_selection.tagged.id
}

output "backup_role_arn" {
  value = aws_iam_role.backup.arn
}
