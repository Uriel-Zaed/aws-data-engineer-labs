# An analyst who may read curated/ and nothing else, and only through an access point.
data "aws_iam_policy_document" "analyst_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account_id}:root"] # users here who may call AssumeRole
    }
  }
}

resource "aws_iam_role" "analyst" {
  name_prefix        = "de-labs-analyst-"
  assume_role_policy = data.aws_iam_policy_document.analyst_trust.json
}

# No permission to read objects here: that comes from the access point policy below.
data "aws_iam_policy_document" "analyst" {
  statement {
    sid       = "DecryptLakeObjects"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.lake.arn]
  }
  statement {
    sid       = "HarmlessCallForTheHttpsTest"
    actions   = ["s3:GetBucketLocation"]
    resources = [aws_s3_bucket.this["lake"].arn]
  }
}

resource "aws_iam_role_policy" "analyst" {
  name   = "analyst"
  role   = aws_iam_role.analyst.id
  policy = data.aws_iam_policy_document.analyst.json
}

resource "aws_s3_access_point" "analyst" {
  name   = "de-labs-analyst"
  bucket = aws_s3_bucket.this["lake"].id

  public_access_block_configuration {
    block_public_acls       = true
    block_public_policy     = true
    ignore_public_acls      = true
    restrict_public_buckets = true
  }

  lifecycle {
    ignore_changes = [policy] # managed by the resource below
  }
}

data "aws_iam_policy_document" "access_point" {
  statement {
    sid       = "ReadCurated"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_access_point.analyst.arn}/object/curated/*"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.analyst.arn]
    }
  }
  statement {
    sid       = "ListCurated"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_access_point.analyst.arn]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.analyst.arn]
    }
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["curated/*"]
    }
  }
}

# A new role takes a few seconds to be known everywhere in AWS. Until then, S3 rejects a policy
# that names it with "Invalid principal", and Terraform does not retry this resource by itself.
resource "terraform_data" "wait_for_role" {
  triggers_replace = aws_iam_role.analyst.arn
  provisioner "local-exec" {
    command = "sleep 20"
  }
}

resource "aws_s3control_access_point_policy" "analyst" {
  access_point_arn = aws_s3_access_point.analyst.arn
  policy           = data.aws_iam_policy_document.access_point.json
  depends_on       = [terraform_data.wait_for_role]
}
