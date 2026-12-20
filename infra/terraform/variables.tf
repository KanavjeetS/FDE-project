variable "name" {
  description = "Name prefix and SSM path segment for this environment."
  type        = string
  default     = "staging"
}

variable "region" {
  description = "AWS region (ADR-24: ap-south-1)."
  type        = string
  default     = "ap-south-1"

  validation {
    condition     = var.region == "ap-south-1"
    error_message = "Phase 9 is written for ap-south-1 only."
  }
}

variable "topology" {
  description = "single = one m7i-flex.large running core, erp and app; cohort = ERPNext on m7i.xlarge plus app on m7i-flex.large."
  type        = string
  default     = "single"

  validation {
    condition     = contains(["single", "cohort"], var.topology)
    error_message = "topology must be \"single\" or \"cohort\"."
  }
}

variable "offline" {
  description = "Offline plan: skip credential, account and metadata checks and avoid every data source. Needs ami_id and az."
  type        = bool
  default     = false
}

variable "ami_id" {
  description = "AMI id. Required when offline = true; otherwise the latest Amazon Linux 2023 x86_64 AMI is looked up."
  type        = string
  default     = ""
}

variable "az" {
  description = "Availability zone. Defaults to <region>a."
  type        = string
  default     = ""
}

variable "vpc_cidr" {
  type    = string
  default = "10.42.0.0/16"
}

variable "subnet_cidr" {
  type    = string
  default = "10.42.1.0/24"
}

variable "admin_cidr" {
  description = "Optional operator IP range (x.x.x.x/32) allowed on 80 and 443. Empty = no inbound at all (SSM port forwarding only)."
  type        = string
  default     = ""

  validation {
    condition     = var.admin_cidr != "0.0.0.0/0"
    error_message = "admin_cidr must not be 0.0.0.0/0."
  }
}

variable "compose_version" {
  description = "Docker Compose plugin version installed by user data."
  type        = string
  default     = "v2.40.3"
}

variable "alert_email" {
  description = "Email for CloudWatch alarms (SNS) and Budgets alerts. Each confirms once by email."
  type        = string
}

variable "monthly_budget_usd" {
  description = "Monthly COST budget in USD; alerts at 50, 80, 100 percent actual and 100 percent forecast."
  type        = number
  default     = 50
}

variable "audit_lock_days" {
  description = "Default Object Lock retention (GOVERNANCE mode) for the audit-anchor bucket."
  type        = number
  default     = 30
}

variable "secret_names" {
  description = "SSM SecureString parameter names created under /ct/<name>/ with a placeholder value. Real values are pushed by infra/deploy/push_secrets.sh."
  type        = set(string)
  default = [
    "PG_PASSWORD",
    "PG_APP_PASSWORD",
    "ERPNEXT_ADMIN_PASSWORD",
    "ERPNEXT_DB_ROOT_PASSWORD",
    "ERPNEXT_SERVICE_API_KEY",
    "ERPNEXT_SERVICE_API_SECRET",
    "KEYCLOAK_ADMIN_PASSWORD",
    "OF_OIDC_CLIENT_SECRET",
    "CT_BRIDGE_CLIENT_SECRET",
    "ACTIONS_TOKEN",
    "ANTHROPIC_API_KEY",
  ]
}

variable "enable_github_oidc" {
  description = "Create the GitHub OIDC role used by deploy-staging.yml."
  type        = bool
  default     = true
}

variable "github_repo" {
  description = "owner/name allowed to assume the OIDC role (main branch only)."
  type        = string
  default     = "KanavjeetS/FDE-project"
}

variable "github_oidc_provider_arn" {
  description = "ARN of an existing GitHub OIDC provider in the account. Empty = create one."
  type        = string
  default     = ""
}
