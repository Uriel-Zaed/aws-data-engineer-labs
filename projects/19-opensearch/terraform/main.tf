data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

# The user or role that deploys this, also if it is an assumed role.
data "aws_iam_session_context" "current" {
  arn = data.aws_caller_identity.current.arn
}

locals {
  domain = "de-labs-search"
}

# One small node: fine for a demo, but not for a real shop. If it fails, the search is gone.
# A real one has at least two nodes in two zones, and three dedicated master nodes.
resource "aws_opensearch_domain" "search" {
  domain_name     = local.domain
  engine_version  = "OpenSearch_3.7"
  access_policies = data.aws_iam_policy_document.access.json

  cluster_config {
    instance_type  = "t3.small.search"
    instance_count = 1
  }

  ebs_options {
    ebs_enabled = true
    volume_type = "gp3"
    volume_size = 10 # GB, the minimum
  }

  encrypt_at_rest {
    enabled = true
  }
  node_to_node_encryption {
    enabled = true
  }
  domain_endpoint_options {
    enforce_https       = true
    tls_security_policy = "Policy-Min-TLS-1-2-PFS-2023-10"
  }
}

# The address is public, but only signed requests of this one user get through.
data "aws_iam_policy_document" "access" {
  statement {
    actions   = ["es:ESHttp*"]
    resources = ["arn:aws:es:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:domain/${local.domain}/*"]
    principals {
      type        = "AWS"
      identifiers = [data.aws_iam_session_context.current.issuer_arn]
    }
  }
}
