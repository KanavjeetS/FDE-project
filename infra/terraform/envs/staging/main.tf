terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "offline" {
  description = "Offline plan flag: skips credential, account-id, region and metadata checks."
  type        = bool
  default     = false
}

variable "topology" {
  type    = string
  default = "single"
}

variable "alert_email" {
  type = string
}

variable "ami_id" {
  type    = string
  default = ""
}

variable "az" {
  type    = string
  default = ""
}

variable "admin_cidr" {
  type    = string
  default = ""
}

variable "monthly_budget_usd" {
  type    = number
  default = 50
}

variable "enable_github_oidc" {
  type    = bool
  default = true
}

variable "github_oidc_provider_arn" {
  type    = string
  default = ""
}

provider "aws" {
  region = "ap-south-1"

  skip_credentials_validation = var.offline
  skip_requesting_account_id  = var.offline
  skip_metadata_api_check     = var.offline
  skip_region_validation      = var.offline

  default_tags {
    tags = {
      Project   = "p2p-control-tower"
      Env       = "staging"
      ManagedBy = "terraform"
    }
  }
}

module "ct" {
  source = "../.."

  name                     = "staging"
  offline                  = var.offline
  topology                 = var.topology
  alert_email              = var.alert_email
  ami_id                   = var.ami_id
  az                       = var.az
  admin_cidr               = var.admin_cidr
  monthly_budget_usd       = var.monthly_budget_usd
  enable_github_oidc       = var.enable_github_oidc
  github_oidc_provider_arn = var.github_oidc_provider_arn
}

output "instance_ids" {
  value = module.ct.instance_ids
}

output "artifacts_bucket" {
  value = module.ct.artifacts_bucket
}

output "github_deploy_role_arn" {
  value = module.ct.github_deploy_role_arn
}
