resource "aws_instance" "host" {
  #checkov:skip=CKV_AWS_88:Public IPv4 is required for outbound internet (no NAT); the security group has no inbound rule and access is SSM only
  #checkov:skip=CKV_AWS_126:Detailed (1 minute) monitoring is a paid add-on; the CloudWatch agent covers memory and disk
  for_each = local.hosts

  ami                         = local.ami_id
  instance_type               = each.value.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.host.id]
  iam_instance_profile        = aws_iam_instance_profile.host.name
  associate_public_ip_address = true
  ebs_optimized               = true
  disable_api_termination     = false
  monitoring                  = false

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = each.value.volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/templates/user_data.sh.tftpl", {
    host_role       = each.key
    profiles        = each.value.profiles
    ssm_path        = local.ssm_path
    compose_version = var.compose_version
    region          = var.region
  })

  tags = {
    Name = "${local.prefix}-${each.key}"
    Role = each.key
  }

  lifecycle {
    ignore_changes = [ami, user_data]
  }
}
