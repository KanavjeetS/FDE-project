output "instance_ids" {
  value = { for k, v in aws_instance.host : k => v.id }
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}

output "audit_bucket" {
  value = aws_s3_bucket.audit.bucket
}

output "ssm_path" {
  value = local.ssm_path
}

output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "github_deploy_role_arn" {
  value = var.enable_github_oidc ? aws_iam_role.github_deploy[0].arn : ""
}
