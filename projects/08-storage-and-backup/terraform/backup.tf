locals {
  backup_tag = "de-labs-daily" # everything with the tag BackupPlan = de-labs-daily is backed up
}

# The table that is backed up, damaged and restored.
resource "aws_dynamodb_table" "orders" {
  name         = "de-labs-backup-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "order_id"

  on_demand_throughput {
    max_read_request_units  = 1000
    max_write_request_units = 1000
  }

  attribute {
    name = "order_id"
    type = "N"
  }

  tags = {
    BackupPlan = local.backup_tag
  }
}

# Deliberately no Vault Lock: in compliance mode nobody could delete the backups. See the README.
resource "aws_backup_vault" "this" {
  name          = "de-labs-vault"
  force_destroy = true # a vault with backups in it cannot be deleted

  # Keeps the role alive until the vault and its backups are gone.
  depends_on = [aws_iam_role_policy_attachment.backup]
}

resource "aws_backup_plan" "daily" {
  name = "de-labs-daily"

  rule {
    rule_name         = "daily"
    target_vault_name = aws_backup_vault.this.name
    schedule          = "cron(0 5 * * ? *)" # 05:00 UTC
    start_window      = 60                  # minutes in which the job may start
    completion_window = 180

    lifecycle {
      delete_after = 7 # days
    }
  }
}

resource "aws_backup_selection" "tagged" {
  name         = "tagged"
  plan_id      = aws_backup_plan.daily.id
  iam_role_arn = aws_iam_role.backup.arn

  selection_tag {
    type  = "STRINGEQUALS"
    key   = "BackupPlan"
    value = local.backup_tag
  }

  depends_on = [aws_iam_role_policy_attachment.backup]
}
