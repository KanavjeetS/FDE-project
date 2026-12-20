# Placeholder values only. Real values come from infra/deploy/push_secrets.sh (stdin, never argv).
resource "aws_ssm_parameter" "secret" {
  #checkov:skip=CKV_AWS_337:The AWS-managed aws/ssm key is accepted for staging placeholders; a CMK is a production item
  for_each    = var.secret_names
  name        = "${local.ssm_path}/${each.key}"
  description = "Set by infra/deploy/push_secrets.sh"
  type        = "SecureString"
  value       = "set-by-push-secrets"

  lifecycle {
    ignore_changes = [value]
  }
}
