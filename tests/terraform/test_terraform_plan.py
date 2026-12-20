"""Security and shape checks on the offline Terraform plan (Phase 9 task 9.7, PHASE_9_PLAN D4).

Each test reads `terraform show -json` of a credential-free plan built by conftest.py. Property
tests run for both topologies (`topology` fixture); shape tests name the topology they check.
Run with: uv run pytest -q tests/terraform
"""

from __future__ import annotations

from typing import Any

REGION = "ap-south-1"
PLACEHOLDER = "set-by-push-secrets"
SSM_PREFIX = "/ct/staging/"
# Mirrors the default of var.secret_names in infra/terraform/variables.tf.
EXPECTED_SECRET_NAMES = {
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
}
OPEN_CIDRS = ("0.0.0.0/0", "::/0")


def managed(plan: dict[str, Any], rtype: str | None = None) -> list[dict[str, Any]]:
    """Managed resource changes (data sources excluded), optionally one resource type."""
    rows = [r for r in plan["resource_changes"] if r["mode"] == "managed"]
    return [r for r in rows if rtype is None or r["type"] == rtype]


def after(change: dict[str, Any]) -> dict[str, Any]:
    value: dict[str, Any] = change["change"]["after"]
    return value


def config_resources(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Configuration of the staging module's resources, keyed by `type.name`."""
    module = plan["configuration"]["root_module"]["module_calls"]["ct"]["module"]
    return {f"{r['type']}.{r['name']}": r for r in module["resources"]}


def bucket_of(config: dict[str, Any]) -> str | None:
    """`type.name` of the S3 bucket a configuration block points at, if any."""
    for ref in config["expressions"]["bucket"]["references"]:
        if ref.startswith("aws_s3_bucket."):
            return ".".join(ref.split(".")[:2])
    return None


def instances(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """EC2 instances keyed by their for_each key (core, or erp and app in cohort)."""
    return {r["index"]: after(r) for r in managed(plan, "aws_instance")}


def ingress_rules(plan: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every ingress rule in the plan, as (address, rule), in both forms Terraform uses."""
    rules: list[tuple[str, dict[str, Any]]] = [
        (r["address"], after(r)) for r in managed(plan, "aws_vpc_security_group_ingress_rule")
    ]
    for r in managed(plan):
        if r["type"] in ("aws_security_group", "aws_default_security_group"):
            for block in after(r).get("ingress") or []:
                rules.append((r["address"], block))
    return rules


def protocol(rule: dict[str, Any]) -> str:
    return str(rule.get("ip_protocol") or rule.get("protocol") or "-1")


def covers_port(rule: dict[str, Any], port: int) -> bool:
    """True when the rule admits the port: all protocols, or a TCP/UDP range containing it."""
    proto = protocol(rule)
    if proto in ("-1", "all"):
        return True
    if proto not in ("tcp", "udp", "6", "17"):
        return False
    low, high = rule.get("from_port"), rule.get("to_port")
    return low is not None and high is not None and low <= port <= high


def cidrs(rule: dict[str, Any]) -> list[str]:
    found = [rule.get("cidr_ipv4"), rule.get("cidr_ipv6")]
    found += list(rule.get("cidr_blocks") or []) + list(rule.get("ipv6_cidr_blocks") or [])
    return [c for c in found if c]


# ── both topologies ────────────────────────────────────────────────────────────


def test_plan_is_offline_and_has_no_errors(plans: dict[str, Any], topology: str) -> None:
    plan = plans[topology]
    assert plan["errored"] is False
    assert plan["variables"]["offline"]["value"] is True
    assert managed(plan), "the plan has no managed resources"


def test_region_is_ap_south_1(plans: dict[str, Any], topology: str) -> None:
    plan = plans[topology]
    provider = plan["configuration"]["provider_config"]["aws"]
    assert provider["expressions"]["region"]["constant_value"] == REGION
    regional = [r for r in managed(plan) if "region" in after(r)]
    assert regional, "no resource records a region; the check would be vacuous"
    for change in regional:
        assert after(change)["region"] == REGION, change["address"]


def test_no_nat_gateway_and_no_elastic_ip(plans: dict[str, Any], topology: str) -> None:
    plan = plans[topology]
    types = {r["type"] for r in managed(plan)}
    assert "aws_nat_gateway" not in types
    assert "aws_eip" not in types


def test_no_security_group_ingress_on_port_22(plans: dict[str, Any], topology: str) -> None:
    offending = [
        address for address, rule in ingress_rules(plans[topology]) if covers_port(rule, 22)
    ]
    assert offending == [], f"ingress admits port 22: {offending}"


def test_no_security_group_ingress_from_anywhere(plans: dict[str, Any], topology: str) -> None:
    offending = [
        (address, cidr)
        for address, rule in ingress_rules(plans[topology])
        for cidr in cidrs(rule)
        if cidr in OPEN_CIDRS
    ]
    assert offending == [], f"ingress from an open CIDR: {offending}"


def test_every_instance_requires_imdsv2(plans: dict[str, Any], topology: str) -> None:
    hosts = instances(plans[topology])
    assert hosts, "no EC2 instance in the plan; the check would be vacuous"
    for key, host in hosts.items():
        options = host["metadata_options"][0]
        assert options["http_tokens"] == "required", key
        assert options["http_endpoint"] == "enabled", key


def test_every_root_volume_is_encrypted(plans: dict[str, Any], topology: str) -> None:
    plan = plans[topology]
    hosts = instances(plan)
    assert hosts, "no EC2 instance in the plan; the check would be vacuous"
    for key, host in hosts.items():
        assert host["root_block_device"][0]["encrypted"] is True, key
    for volume in managed(plan, "aws_ebs_volume"):
        assert after(volume)["encrypted"] is True, volume["address"]


def test_every_bucket_has_all_four_public_access_blocks(
    plans: dict[str, Any], topology: str
) -> None:
    plan = plans[topology]
    configs = config_resources(plan)
    buckets = [f"{r['type']}.{r['name']}" for r in managed(plan, "aws_s3_bucket")]
    assert len(buckets) >= 2, "expected the artifacts and audit buckets"
    blocks: dict[str, dict[str, Any]] = {}
    for change in managed(plan, "aws_s3_bucket_public_access_block"):
        bucket = bucket_of(configs[f"{change['type']}.{change['name']}"])
        assert bucket is not None, f"{change['address']} does not reference a bucket"
        blocks[bucket] = after(change)
    for bucket in buckets:
        assert bucket in blocks, f"{bucket} has no public access block"
        flags = {
            k: blocks[bucket][k]
            for k in (
                "block_public_acls",
                "block_public_policy",
                "ignore_public_acls",
                "restrict_public_buckets",
            )
        }
        assert all(v is True for v in flags.values()), f"{bucket}: {flags}"


def test_anchors_bucket_has_object_lock(plans: dict[str, Any], topology: str) -> None:
    plan = plans[topology]
    anchors = [r for r in managed(plan, "aws_s3_bucket") if "audit-anchors" in after(r)["bucket"]]
    assert len(anchors) == 1, "expected exactly one audit-anchors bucket"
    anchor = anchors[0]
    assert after(anchor)["object_lock_enabled"] is True
    anchor_name = f"{anchor['type']}.{anchor['name']}"
    configs = config_resources(plan)
    locks = [
        after(r)
        for r in managed(plan, "aws_s3_bucket_object_lock_configuration")
        if bucket_of(configs[f"{r['type']}.{r['name']}"]) == anchor_name
    ]
    assert len(locks) == 1, "the anchors bucket has no object lock configuration"
    retention = locks[0]["rule"][0]["default_retention"][0]
    assert retention["mode"] == "GOVERNANCE"
    assert retention["days"] == 30


def test_ssm_parameters_are_securestring_placeholders(plans: dict[str, Any], topology: str) -> None:
    params = [after(r) for r in managed(plans[topology], "aws_ssm_parameter")]
    assert len(params) == len(EXPECTED_SECRET_NAMES)
    assert {p["name"] for p in params} == {f"{SSM_PREFIX}{n}" for n in EXPECTED_SECRET_NAMES}
    for param in params:
        assert param["type"] == "SecureString", param["name"]
        assert param["value"] == PLACEHOLDER, param["name"]


def test_budget_has_actual_and_forecast_alerts(plans: dict[str, Any], topology: str) -> None:
    budgets = [after(r) for r in managed(plans[topology], "aws_budgets_budget")]
    assert len(budgets) == 1, "expected one monthly budget"
    budget = budgets[0]
    assert budget["budget_type"] == "COST"
    assert budget["time_unit"] == "MONTHLY"
    assert budget["limit_unit"] == "USD"
    assert float(budget["limit_amount"]) == 50
    notes = budget["notification"]
    assert all(n["subscriber_email_addresses"] for n in notes), "a notification has no recipient"
    actual = sorted(n["threshold"] for n in notes if n["notification_type"] == "ACTUAL")
    forecast = sorted(n["threshold"] for n in notes if n["notification_type"] == "FORECASTED")
    assert actual == [50, 80, 100]
    assert forecast == [100]


# ── topology shape ─────────────────────────────────────────────────────────────


def test_single_topology_plans_m7i_flex_large_and_no_ingress(plans: dict[str, Any]) -> None:
    plan = plans["single"]
    assert {k: v["instance_type"] for k, v in instances(plan).items()} == {"core": "m7i-flex.large"}
    # admin_cidr is empty in offline.tfvars, so the group has no inbound rule at all (D3).
    assert ingress_rules(plan) == []


def test_cohort_topology_plans_m7i_xlarge(plans: dict[str, Any]) -> None:
    hosts = {k: v["instance_type"] for k, v in instances(plans["cohort"]).items()}
    assert hosts == {"erp": "m7i.xlarge", "app": "m7i-flex.large"}


def test_cohort_group_ingress_is_explicit_tcp_ports_only(plans: dict[str, Any]) -> None:
    """Host-to-host traffic is the ERPNext HTTP port and nothing else (never all protocols)."""
    rules = ingress_rules(plans["cohort"])
    assert rules, "cohort plans no host-to-host ingress; the check would be vacuous"
    ports = set()
    for address, rule in rules:
        assert protocol(rule) == "tcp", f"{address} is not a TCP-only rule"
        assert rule["from_port"] == rule["to_port"], address
        assert not covers_port(rule, 22), address
        ports.add(rule["to_port"])
    assert ports == {8080}
