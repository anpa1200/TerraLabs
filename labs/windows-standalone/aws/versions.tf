terraform {
  required_version = ">= 1.11.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

provider "aws" {
  region = var.aws_region
  # Report exhausted AZ capacity promptly instead of retrying for nearly an hour.
  max_retries = 2
  retry_mode  = "standard"
  default_tags {
    tags = merge(var.tags, { Project = "TerraLabs", Lab = local.name, ManagedBy = "terraform" })
  }
}
