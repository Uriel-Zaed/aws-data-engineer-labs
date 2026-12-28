locals {
  partners = toset(["alpha", "beta"])
}

# An SFTP server with S3 as its disk. It costs $0.30 an hour from here until it is deleted, also
# when nobody uses it, and also when it is stopped.
resource "aws_transfer_server" "sftp" {
  protocols              = ["SFTP"]
  domain                 = "S3" # the other choice is EFS
  endpoint_type          = "PUBLIC"
  identity_provider_type = "SERVICE_MANAGED" # users and their SSH keys are kept by the service
  security_policy_name   = "TransferSecurityPolicy-2025-03"
  logging_role           = aws_iam_role.this["log"].arn
  force_destroy          = true # also when the demo has added keys to the users
  depends_on             = [aws_iam_role_policy.this, terraform_data.wait_for_roles]

  # Some programs set the time of a file after uploading it, which S3 cannot do. Ignore that
  # instead of reporting an error.
  protocol_details {
    set_stat_option = "ENABLE_NO_OP"
  }
}

# The service writes to a group with this name. The role may not create it, so it is always ours.
resource "aws_cloudwatch_log_group" "sftp" {
  name              = "/aws/transfer/${aws_transfer_server.sftp.id}"
  retention_in_days = 1
}

# To a partner, their own folder looks like the whole disk. The demo adds the SSH keys.
resource "aws_transfer_user" "partner" {
  for_each            = local.partners
  server_id           = aws_transfer_server.sftp.id
  user_name           = each.key
  role                = aws_iam_role.this[each.key].arn
  home_directory_type = "LOGICAL"

  home_directory_mappings {
    entry  = "/"
    target = "/${aws_s3_bucket.this["landing"].id}/partners/${each.key}"
  }
}
