resource "aws_security_group" "host" {
  name        = "${local.prefix}-host"
  description = "ct host: no inbound by default; egress to web ports and DNS only"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${local.prefix}-host" }
}

# Egress limited to what the host needs: package and image pulls (443, 80) and DNS.
resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.host.id
  description       = "HTTPS out (SSM, S3, CloudWatch, image pulls)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "http" {
  security_group_id = aws_security_group.host.id
  description       = "HTTP out (OS package mirrors)"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "dns_udp" {
  security_group_id = aws_security_group.host.id
  description       = "DNS (VPC resolver)"
  ip_protocol       = "udp"
  from_port         = 53
  to_port           = 53
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_vpc_security_group_egress_rule" "dns_tcp" {
  security_group_id = aws_security_group.host.id
  description       = "DNS over TCP (VPC resolver)"
  ip_protocol       = "tcp"
  from_port         = 53
  to_port           = 53
  cidr_ipv4         = var.vpc_cidr
}

# Cohort topology: the app host reaches ERPNext over HTTP (8080, the REST loader and actions); that
# is the only host-to-host dependency (core Postgres lives on the app host, MariaDB stays on the
# ERPNext host). Explicit TCP only, never all protocols, so port 22 is not admitted between hosts.
resource "aws_vpc_security_group_ingress_rule" "self_erpnext_http" {
  count                        = var.topology == "cohort" ? 1 : 0
  security_group_id            = aws_security_group.host.id
  description                  = "App host to ERPNext HTTP inside the group"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.host.id
}

resource "aws_vpc_security_group_egress_rule" "self_erpnext_http" {
  count                        = var.topology == "cohort" ? 1 : 0
  security_group_id            = aws_security_group.host.id
  description                  = "App host to ERPNext HTTP inside the group"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.host.id
}

# Optional: operator IP only. Empty admin_cidr means no inbound rule at all.
resource "aws_vpc_security_group_ingress_rule" "admin_http" {
  count             = var.admin_cidr == "" ? 0 : 1
  security_group_id = aws_security_group.host.id
  description       = "Operator HTTP"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = var.admin_cidr
}

resource "aws_vpc_security_group_ingress_rule" "admin_https" {
  count             = var.admin_cidr == "" ? 0 : 1
  security_group_id = aws_security_group.host.id
  description       = "Operator HTTPS"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = var.admin_cidr
}
