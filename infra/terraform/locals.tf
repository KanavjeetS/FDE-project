data "aws_partition" "this" {}

data "aws_caller_identity" "this" {
  count = var.offline ? 0 : 1
}

data "aws_ssm_parameter" "al2023" {
  count = var.offline ? 0 : 1
  name  = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  partition  = data.aws_partition.this.partition
  account_id = var.offline ? "000000000000" : data.aws_caller_identity.this[0].account_id
  az         = var.az != "" ? var.az : "${var.region}a"
  ami_id     = var.offline ? var.ami_id : (var.ami_id != "" ? var.ami_id : data.aws_ssm_parameter.al2023[0].value)
  prefix     = "ct-${var.name}"
  ssm_path   = "/ct/${var.name}"

  hosts = var.topology == "single" ? {
    core = { instance_type = "m7i-flex.large", volume_gb = 80, profiles = "core,erp,app" }
    } : {
    erp = { instance_type = "m7i.xlarge", volume_gb = 150, profiles = "erp" }
    app = { instance_type = "m7i-flex.large", volume_gb = 60, profiles = "core,app" }
  }

  secret_arn_pattern = "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter${local.ssm_path}/*"
}
