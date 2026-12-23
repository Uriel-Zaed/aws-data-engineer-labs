terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "s3" {} # scripts/lab.sh supplies the bucket and key
}

provider "aws" {
  region = "us-east-1"
  default_tags {
    tags = {
      Project = "aws-data-engineer-labs"
      Lab     = "07-redshift-integrations"
    }
  }
}
