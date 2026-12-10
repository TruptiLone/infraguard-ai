terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # State stays local until a real deployment is approved; a shared deployment would use an
  # S3 backend with a DynamoDB lock table (see README.md).
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "infraguard"
      ManagedBy = "terraform"
      Env       = var.environment
    }
  }
}
