"""Offline checks of the five p2p action manifests (task 2.14, spec sections 3.1-3.10).

Runs in make test-py with no Docker and no Node: it parses packs/p2p/schema (ODL, by line pattern),
packs/p2p/permissions/p2p-roles.fga and the YAML manifests, then checks the rules of spec 3.1 and
the owner's requirements (hold records who and why, release over EUR 10,000 needs a second
approver, the admin role never holds a business permission). check_actions.mjs runs the open-foundry
parser over the same files; this test is the independent check of properties and refusals.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK = REPO_ROOT / "packs" / "p2p"
ACTIONS_DIR = PACK / "actions"
EXPECTED_ORDER = [
    "actions/hold-invoice.yaml",
    "actions/release-invoice.yaml",
    "actions/raise-purchase-order.yaml",
    "actions/approve-purchase-order.yaml",
    "actions/open-supplier-query.yaml",
]
BUSINESS_ROLES = {"buyer", "ap_clerk", "ap_manager", "approver", "analyst", "bridge"}
WEBHOOK_ENV_NAMES = {"ACTIONS_URL", "ACTIONS_TOKEN"}

_OBJECT_HEADER = re.compile(r"^type (\w+) @objectType\b.*\{$")
_ACTION_HEADER = re.compile(r'^type (\w+) @actionType\(permission: "(\w+)"\) \{$')
_FIELD = re.compile(r"^\s+(\w+):\s*(\[?\w+!?\]?)")
_REFERENCE = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)(?!\w)(?!\s*\()")
_DOT_PATH = re.compile(r"^[A-Za-z_]\w*(?:\.\w+)+$")
_STRING_LITERAL = re.compile(r"'[^']*'|\"[^\"]*\"")
_INT_COMPARE = re.compile(r"(?:[<>]=?|[!=]=)\s*\d+(?![\d.])")
_SIZE_COMPARE = re.compile(r"size\([^()]*\)\s*(?:[<>]=?|[!=]=)\s*\d+")


@dataclass(frozen=True)
class ActionType:
    name: str
    permission: str
    params: dict[str, str]


def _parse_schema() -> tuple[dict[str, set[str]], dict[str, ActionType]]:
    """Object types with their property names, and action types with their @param types."""
    objects: dict[str, set[str]] = {}
    actions: dict[str, ActionType] = {}
    for odl in sorted((PACK / "schema").glob("*.odl")):
        lines = odl.read_text(encoding="utf-8").splitlines()
        index = 0
        while index < len(lines):
            obj = _OBJECT_HEADER.match(lines[index])
            act = _ACTION_HEADER.match(lines[index])
            if obj is None and act is None:
                index += 1
                continue
            fields: list[tuple[str, str, bool]] = []
            index += 1
            while lines[index].strip() != "}":
                field = _FIELD.match(lines[index])
                if field is not None:
                    fields.append((field.group(1), field.group(2), "@param" in lines[index]))
                index += 1
            if obj is not None:
                objects[obj.group(1)] = {name for name, _, _ in fields}
            if act is not None:
                params = {name: type_ for name, type_, is_param in fields if is_param}
                actions[act.group(1)] = ActionType(act.group(1), act.group(2), params)
            index += 1
    return objects, actions


def _parse_fga() -> dict[str, set[str]]:
    """Relations defined on each type of p2p-roles.fga, keyed by the type name."""
    relations: dict[str, set[str]] = {}
    current = ""
    for line in (PACK / "permissions" / "p2p-roles.fga").read_text(encoding="utf-8").splitlines():
        if line.startswith("type "):
            current = line.split()[1]
            relations.setdefault(current, set())
        define = re.match(r"^\s+define (\w+):", line)
        if define is not None:
            relations[current].add(define.group(1))
    return relations


def _snake(type_name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", type_name).lower()


def _bare_type(declared: str) -> str:
    return declared.strip("[]!")


OBJECTS, ACTION_TYPES = _parse_schema()
FGA_RELATIONS = _parse_fga()


def _manifest(rel: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((PACK / rel).read_text(encoding="utf-8"))
    return loaded


MANIFESTS = {rel: _manifest(rel) for rel in EXPECTED_ORDER}


def _action_type(rel: str) -> ActionType:
    return ACTION_TYPES[MANIFESTS[rel]["action"]]


def _all_expressions(manifest: dict[str, Any]) -> list[str]:
    """Every CEL string of a manifest: preconditions, effect conditions and set values."""
    expressions = [pre["expr"] for pre in manifest["preconditions"]]
    for effect in manifest["effects"]:
        if "condition" in effect:
            expressions.append(effect["condition"])
        expressions.extend(v for v in effect.get("set", {}).values() if isinstance(v, str))
    return expressions


def _walk_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _walk_strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in _walk_strings(item)]
    return []


def _ref_problems(expr: str, action: ActionType) -> list[str]:
    """Unknown roots or properties in one CEL expression or webhook reference."""
    problems: list[str] = []
    stripped = _STRING_LITERAL.sub("''", expr)
    for root, prop in _REFERENCE.findall(stripped):
        if root in action.params:
            type_name = _bare_type(action.params[root])
            if type_name not in OBJECTS:
                problems.append(f"{expr!r}: {root} is not an object parameter")
            elif prop not in OBJECTS[type_name]:
                problems.append(f"{expr!r}: {type_name} has no property {prop}")
        elif root == "params":
            if prop not in action.params:
                problems.append(f"{expr!r}: {action.name} has no parameter {prop}")
        elif root == "actor":
            if prop not in {"id", "roles", "type"}:
                problems.append(f"{expr!r}: actor has no {prop}")
        elif root == "action":
            if prop not in {"id", "type"}:
                problems.append(f"{expr!r}: action has no {prop}")
        else:
            problems.append(f"{expr!r}: unknown root {root}")
    return problems


def _target_type(action: ActionType) -> str | None:
    """Object type of the first object parameter: the FGA target (spec 3.1, V2)."""
    for type_ in action.params.values():
        if _bare_type(type_) in OBJECTS:
            return _bare_type(type_)
    return None


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_manifest_file_exists_and_names_a_declared_action(rel: str) -> None:
    assert (PACK / rel).is_file()
    assert MANIFESTS[rel]["action"] in ACTION_TYPES
    assert MANIFESTS[rel]["version"] == 1


def test_pack_lists_the_five_manifests_in_order() -> None:
    pack = yaml.safe_load((PACK / "pack.yaml").read_text(encoding="utf-8"))
    assert pack["actions"] == EXPECTED_ORDER


def test_every_manifest_file_is_listed() -> None:
    on_disk = sorted(f"actions/{path.name}" for path in ACTIONS_DIR.glob("*.yaml"))
    assert on_disk == sorted(EXPECTED_ORDER)


def test_pack_keeps_its_version_and_consent_section() -> None:
    pack = yaml.safe_load((PACK / "pack.yaml").read_text(encoding="utf-8"))
    assert pack["version"] == "0.2.0"
    assert "Organization" in pack["consent"]["exemptObjectTypes"]
    assert "AuditRecord" in pack["consent"]["exemptObjectTypes"]


def test_actions_odl_declares_the_five_types_with_their_permissions() -> None:
    assert {name: t.permission for name, t in ACTION_TYPES.items()} == {
        "HoldInvoice": "can_hold",
        "ReleaseInvoice": "can_release",
        "RaisePurchaseOrder": "can_raise_po",
        "ApprovePurchaseOrder": "can_approve",
        "OpenSupplierQuery": "can_query",
    }


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_fga_target_is_the_first_object_param_and_has_the_permission(rel: str) -> None:
    action = _action_type(rel)
    target = _target_type(action)
    assert target is not None
    assert action.permission in FGA_RELATIONS[_snake(target)]


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_admin_never_holds_a_business_permission(rel: str) -> None:
    for line in (PACK / "permissions" / "p2p-roles.fga").read_text(encoding="utf-8").splitlines():
        if re.match(r"^\s+define can_", line):
            assert not re.search(r"\badmin\b", line), line
    for expr in _all_expressions(MANIFESTS[rel]):
        assert "admin" not in expr


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_every_role_check_names_a_business_role(rel: str) -> None:
    for expr in _all_expressions(MANIFESTS[rel]):
        for role in re.findall(r"hasRole\(\s*'([^']*)'\s*\)", expr):
            assert role in BUSINESS_ROLES, f"{rel}: hasRole({role!r})"


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_every_precondition_has_a_refusal_message(rel: str) -> None:
    for pre in MANIFESTS[rel]["preconditions"]:
        assert isinstance(pre["error"], str)
        assert len(pre["error"].strip()) >= 10


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_every_cel_reference_is_a_declared_property(rel: str) -> None:
    action = _action_type(rel)
    manifest = MANIFESTS[rel]
    problems: list[str] = []
    for expr in _all_expressions(manifest):
        problems.extend(_ref_problems(expr, action))
    for effect in manifest["effects"]:
        target_type = _bare_type(action.params[effect["target"]])
        for key in effect.get("set", {}):
            if key not in OBJECTS[target_type]:
                problems.append(f"set {key}: {target_type} has no such property")
    assert problems == []


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_webhook_references_are_declared_properties(rel: str) -> None:
    action = _action_type(rel)
    webhook_body = MANIFESTS[rel]["sideEffects"][0]["config"]["body"]
    problems: list[str] = []
    for text in _walk_strings(webhook_body):
        if _DOT_PATH.match(text):
            problems.extend(_ref_problems(text, action))
    assert problems == []


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_each_manifest_has_one_webhook_and_rolls_back_all(rel: str) -> None:
    manifest = MANIFESTS[rel]
    assert len(manifest["sideEffects"]) == 1
    webhook = manifest["sideEffects"][0]
    assert webhook["name"] == "notifyActions"
    assert webhook["type"] == "webhook"
    assert manifest["rollback"]["onSideEffectFailure"] == "ROLLBACK_ALL"


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_webhook_body_follows_the_templating_rules(rel: str) -> None:
    """Spec 3.2 and D5: the body is always given, has no ${...}, and names its fields explicitly."""
    action = _action_type(rel)
    config = MANIFESTS[rel]["sideEffects"][0]["config"]
    body = config["body"]
    assert isinstance(body, dict)
    assert "${" not in json.dumps(body)
    assert body["contract_version"] == 1
    assert body["of_action_id"] == "action.id"
    assert body["action_type"] == "action.type"
    assert body["actor_id"] == "actor.id"
    assert body["target_type"] in OBJECTS
    target_param = next(
        name for name, type_ in action.params.items() if _bare_type(type_) == body["target_type"]
    )
    assert body["target_key"] == f"{target_param}.id"
    assert isinstance(body["params"], dict)
    assert all(isinstance(v, str | None) for v in body["params"].values())
    for value in body["params"].values():
        assert value is None or value.split(".")[0] in {"params", *action.params}
    assert "params" not in body["params"].values()


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_webhook_url_and_headers_use_only_the_allowed_variables(rel: str) -> None:
    config = MANIFESTS[rel]["sideEffects"][0]["config"]
    assert config["url"] == f"${{ACTIONS_URL}}/actions/{MANIFESTS[rel]['action']}"
    assert config["headers"] == {
        "Authorization": "Bearer ${ACTIONS_TOKEN}",
        "Idempotency-Key": "action.id",
    }
    assert isinstance(config["timeoutMs"], int)
    assert isinstance(MANIFESTS[rel]["sideEffects"][0]["retries"], int)
    url_references = re.findall(r"\b(?:params|actor|action|now)\.\w+", config["url"])
    assert url_references == []


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_only_allowlisted_environment_names_appear(rel: str) -> None:
    text = (PACK / rel).read_text(encoding="utf-8")
    assert set(re.findall(r"\$\{(\w+)\}", text)) <= WEBHOOK_ENV_NAMES


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_cel_compares_numbers_only_as_floats_except_size(rel: str) -> None:
    """Spec 3.1: CEL numbers are doubles, so compare with 0.0. size() is an int and is exempt."""
    expressions = [_SIZE_COMPARE.sub("", expr) for expr in _all_expressions(MANIFESTS[rel])]
    for expr in expressions:
        assert _INT_COMPARE.search(_STRING_LITERAL.sub("''", expr)) is None, expr


@pytest.mark.parametrize("rel", EXPECTED_ORDER)
def test_string_params_are_guarded_before_use(rel: str) -> None:
    """Spec 3.1: params are not type-checked, so CEL guards a string param with type() or has()."""
    action = _action_type(rel)
    string_params = [name for name, type_ in action.params.items() if _bare_type(type_) == "String"]
    for name in string_params:
        for expr in _all_expressions(MANIFESTS[rel]):
            if f"params.{name}." in expr:
                assert f"type(params.{name}) == string" in expr or f"has(params.{name})" in expr, (
                    expr
                )


def test_hold_invoice_requires_a_bounded_reason_and_records_who_and_why() -> None:
    manifest = MANIFESTS["actions/hold-invoice.yaml"]
    exprs = [pre["expr"] for pre in manifest["preconditions"]]
    assert any(
        "type(params.reason) == string" in e and "matches('[^[:space:]]')" in e for e in exprs
    )
    assert "size(params.reason) <= 500" in exprs
    assert "reason" in ACTION_TYPES["HoldInvoice"].params
    assert ACTION_TYPES["HoldInvoice"].params["reason"] == "String!"
    effect = manifest["effects"][0]
    assert effect["set"]["holdComment"] == "params.reason"
    body = manifest["sideEffects"][0]["config"]["body"]
    assert body["actor_id"] == "actor.id"
    assert body["params"]["reason"] == "params.reason"


def test_release_over_10000_needs_a_second_approver_other_than_the_actor() -> None:
    manifest = MANIFESTS["actions/release-invoice.yaml"]
    pre = next(p for p in manifest["preconditions"] if "amountEur <= 10000.0" in p["expr"])
    assert "has(params.secondApproverId)" in pre["expr"]
    assert "params.secondApproverId != actor.id" in pre["expr"]
    assert "EUR 10,000" in pre["error"]
    assert ACTION_TYPES["ReleaseInvoice"].params["secondApproverId"] == "String"


@pytest.mark.parametrize(
    ("rel", "reversible"),
    [
        ("actions/hold-invoice.yaml", True),
        ("actions/release-invoice.yaml", True),
        ("actions/raise-purchase-order.yaml", True),
        ("actions/approve-purchase-order.yaml", True),
        ("actions/open-supplier-query.yaml", False),
    ],
)
def test_reversible_metadata_matches_the_design(rel: str, reversible: bool) -> None:
    assert MANIFESTS[rel]["reversible"] is reversible


def test_raise_and_query_have_no_ontology_effects_and_the_others_update_one_object() -> None:
    assert MANIFESTS["actions/raise-purchase-order.yaml"]["effects"] == []
    assert MANIFESTS["actions/open-supplier-query.yaml"]["effects"] == []
    assert MANIFESTS["actions/hold-invoice.yaml"]["effects"][0]["target"] == "invoice"
    assert MANIFESTS["actions/release-invoice.yaml"]["effects"][0]["set"] == {"onHold": False}
    approve = MANIFESTS["actions/approve-purchase-order.yaml"]["effects"][0]
    assert approve["set"] == {"status": "'APPROVED'"}
