data "aws_iam_policy_document" "trust" {
  for_each = { server = "ec2.amazonaws.com", backup = "backup.amazonaws.com" }
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = [each.value]
    }
  }
}

# Lets Systems Manager run commands on the servers, so they need no SSH and no open port.
resource "aws_iam_role" "server" {
  name_prefix        = "de-labs-server-"
  assume_role_policy = data.aws_iam_policy_document.trust["server"].json
}

resource "aws_iam_role_policy_attachment" "server" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "server" {
  name_prefix = "de-labs-server-"
  role        = aws_iam_role.server.name
}

# AWS Backup works with this role, both to back up and to restore.
resource "aws_iam_role" "backup" {
  name_prefix        = "de-labs-backup-"
  assume_role_policy = data.aws_iam_policy_document.trust["backup"].json
}

resource "aws_iam_role_policy_attachment" "backup" {
  for_each = toset([
    "AWSBackupServiceRolePolicyForBackup",
    "AWSBackupServiceRolePolicyForRestores",
  ])
  role       = aws_iam_role.backup.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/${each.key}"
}
