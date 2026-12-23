# One role for all shoppers. The session tag customer_id says which shopper is signed in,
# and the policy compares it with the partition key. In a real app, Cognito sets the tag.
data "aws_iam_policy_document" "shopper_trust" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account_id}:root"] # users here who may call AssumeRole
    }
  }
}

resource "aws_iam_role" "shopper" {
  name_prefix        = "de-labs-shopper-"
  assume_role_policy = data.aws_iam_policy_document.shopper_trust.json
}

data "aws_iam_policy_document" "shopper" {
  statement {
    sid       = "OwnOrdersPublicColumns"
    actions   = ["dynamodb:Query"]
    resources = [aws_dynamodb_table.orders.arn] # not the indexes

    # Rows: only the shopper's own partition key.
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:LeadingKeys"
      values   = ["$${aws:PrincipalTag/customer_id}"]
    }
    # Columns: everything except fraud_score.
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "dynamodb:Attributes"
      values   = ["customer_id", "order_key", "status", "total_cents"]
    }
    # The request has to name its columns, otherwise it would mean "all of them".
    condition {
      test     = "StringEquals"
      variable = "dynamodb:Select"
      values   = ["SPECIFIC_ATTRIBUTES"]
    }
  }
}

resource "aws_iam_role_policy" "shopper" {
  name   = "own-orders"
  role   = aws_iam_role.shopper.id
  policy = data.aws_iam_policy_document.shopper.json
}
