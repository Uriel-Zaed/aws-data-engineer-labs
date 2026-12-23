# Two servers in two Availability Zones.
data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_instance" "server" {
  for_each                    = local.servers
  ami                         = data.aws_ssm_parameter.ami.insecure_value
  instance_type               = local.instance_type
  subnet_id                   = data.aws_subnet.this[each.key].id
  vpc_security_group_ids      = [aws_security_group.servers.id]
  associate_public_ip_address = true # for outbound traffic; the security group lets nothing in
  iam_instance_profile        = aws_iam_instance_profile.server.name

  metadata_options {
    http_tokens = "required" # IMDSv2 only
  }

  root_block_device {
    volume_type = "gp3"
    encrypted   = true
  }

  tags = {
    Name = "de-labs-${each.key}"
  }

  lifecycle {
    ignore_changes = [ami] # a new image release must not replace a running server
  }

  # The permissions come first, because the SSM agent retries slowly if its first call is refused.
  # The mount targets come first, so that destroy stops the servers before it takes EFS away.
  depends_on = [
    aws_iam_role_policy_attachment.server,
    aws_efs_mount_target.this,
    aws_efs_file_system_policy.shared,
  ]
}

# EBS: a disk in one zone, for one instance.
resource "aws_ebs_volume" "data" {
  availability_zone = local.servers.a
  size              = 1
  type              = "gp3"
  encrypted         = true

  tags = {
    Name       = "de-labs-data"
    BackupPlan = local.backup_tag
  }

  lifecycle {
    ignore_changes = [size] # the demo grows it, and a volume cannot shrink back
  }
}

resource "aws_volume_attachment" "data" {
  device_name                    = "/dev/sdf"
  volume_id                      = aws_ebs_volume.data.id
  instance_id                    = aws_instance.server["a"].id
  stop_instance_before_detaching = true # the disk is still mounted when destroy runs
}

# EFS: a file system for the whole region, with one network entry point per zone.
resource "aws_efs_file_system" "shared" {
  encrypted       = true
  throughput_mode = "elastic" # pay for what is read and written

  tags = {
    Name = "de-labs-shared"
  }
}

resource "aws_efs_mount_target" "this" {
  for_each        = local.servers
  file_system_id  = aws_efs_file_system.shared.id
  subnet_id       = data.aws_subnet.this[each.key].id
  security_groups = [aws_security_group.efs.id]
}

data "aws_iam_policy_document" "efs" {
  statement {
    sid = "MountThroughMountTargets"
    actions = [
      "elasticfilesystem:ClientMount",
      "elasticfilesystem:ClientWrite",
      "elasticfilesystem:ClientRootAccess",
    ]
    resources = [aws_efs_file_system.shared.arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "elasticfilesystem:AccessedViaMountTarget"
      values   = ["true"]
    }
  }
  statement {
    sid       = "DenyUnencryptedTraffic"
    effect    = "Deny"
    actions   = ["*"]
    resources = [aws_efs_file_system.shared.arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_efs_file_system_policy" "shared" {
  file_system_id = aws_efs_file_system.shared.id
  policy         = data.aws_iam_policy_document.efs.json
}
