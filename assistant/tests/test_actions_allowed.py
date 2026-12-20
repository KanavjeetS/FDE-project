"""Allowed actions, the mirror of the action service's routes, and the static pre-check
(PHASE_7_PLAN D7, D8; 7.2).

Three kinds of check:
- the rule table: every rule in logic/rules/manifest.json has its allowed set, and that set is the
  recommended_action the rule's spec in logic/src/ct_logic/specs/ names (read with ast, not run);
- the parity test: the mirror in ct_assistant.actions_allowed equals ct_actions.api._ROUTES field
  for field (target type, ERP name rule, parameter kinds). This is the only test that imports
  ct_actions; the package under test does not;
- the pre-check, as pure functions over a target snapshot.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Final

import pytest

from ct_actions.api import _ROUTES
from ct_assistant.actions_allowed import (
    ROUTE_SPECS,
    RULE_ACTIONS,
    AssistantAction,
    TargetState,
    allowed_actions,
    static_precheck,
)

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "logic/rules/manifest.json"
SPECS = REPO / "logic/src/ct_logic/specs"

ROUTED_BY_ASSISTANT: Final = {"HoldInvoice", "ApprovePurchaseOrder", "OpenSupplierQuery"}
NEVER_PROPOSED: Final = {"ReleaseInvoice", "RaisePurchaseOrder"}
CONTROL: Final = {"NO_ACTION", "DISMISS"}
OPEN: Final = TargetState(exists=True, on_hold=False, approved=False)


# 1. The rule table -----------------------------------------------------------------------------


def _spec_actions() -> dict[str, set[str]]:
    """The recommended_action literals of each rule spec, found by reading the source."""
    found: dict[str, set[str]] = {}
    for path in sorted(SPECS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rule_ids = [
            node.value.value
            for node in ast.walk(tree)
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "rule_id"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ]
        if not rule_ids:
            continue
        actions: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "recommended_action":
                actions.update(
                    sub.value
                    for sub in ast.walk(node.value)
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                )
        found[rule_ids[0]] = actions
    return found


def test_the_rules_are_exactly_the_manifest_rules() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(RULE_ACTIONS) == set(manifest)


def test_each_rule_recommends_what_its_spec_says() -> None:
    specs = _spec_actions()
    assert set(specs) == set(RULE_ACTIONS)
    for rule, actions in specs.items():
        assert set(RULE_ACTIONS[rule]) == actions, rule


def test_the_assistant_never_proposes_release_or_raise() -> None:
    names = {action.value for action in AssistantAction}
    assert names.isdisjoint(NEVER_PROPOSED)
    assert names == ROUTED_BY_ASSISTANT | CONTROL
    for rule in RULE_ACTIONS:
        assert NEVER_PROPOSED.isdisjoint({a.value for a in allowed_actions(rule)}), rule


def test_every_rule_may_be_answered_with_no_action_or_dismiss() -> None:
    for rule in RULE_ACTIONS:
        assert {AssistantAction.NO_ACTION, AssistantAction.DISMISS} <= allowed_actions(rule)


def test_a_rule_gets_only_its_own_recommended_action_and_the_controls() -> None:
    assert allowed_actions("R1") == {
        AssistantAction.HOLD_INVOICE,
        AssistantAction.NO_ACTION,
        AssistantAction.DISMISS,
    }
    assert allowed_actions("R7") == {AssistantAction.NO_ACTION, AssistantAction.DISMISS}


def test_an_unknown_rule_has_no_allowed_actions_and_the_pre_check_refuses() -> None:
    with pytest.raises(ValueError, match="unknown rule"):
        allowed_actions("R99")
    result = static_precheck("R99", "NO_ACTION", "invoice.x", {}, OPEN)
    assert not result.ok
    assert result.violations == ("ACTION_NOT_ALLOWED",)


# 2. Parity with ct_actions.api._ROUTES -----------------------------------------------------------


def test_the_mirror_covers_the_routes_the_assistant_may_propose() -> None:
    assert set(ROUTE_SPECS) == ROUTED_BY_ASSISTANT


def test_the_routes_the_assistant_never_proposes_are_the_other_two() -> None:
    assert set(_ROUTES) - set(ROUTE_SPECS) == NEVER_PROPOSED


@pytest.mark.parametrize("name", sorted(ROUTED_BY_ASSISTANT))
def test_the_mirror_equals_the_action_service_route(name: str) -> None:
    route = _ROUTES[name]
    spec = ROUTE_SPECS[name]
    assert spec.target_type == route.target_type
    assert spec.erp_name_required == route.erp_name_required
    assert dict(spec.params) == dict(route.params)


# 3. Static pre-check (D8) -------------------------------------------------------------------------


def test_a_hold_on_an_open_invoice_of_an_invoice_rule_passes() -> None:
    result = static_precheck(
        "R1", "HoldInvoice", "inv.acme.1001", {"reason": "GAP over tolerance"}, OPEN
    )
    assert result.ok
    assert result.violations == ()


def test_an_action_the_rule_does_not_allow_is_refused() -> None:
    result = static_precheck("R1", "ApprovePurchaseOrder", "po.acme.9", {}, OPEN)
    assert not result.ok
    assert "ACTION_NOT_ALLOWED" in result.violations


@pytest.mark.parametrize("name", sorted(NEVER_PROPOSED))
def test_release_and_raise_are_refused_for_every_rule(name: str) -> None:
    for rule in RULE_ACTIONS:
        result = static_precheck(rule, name, "inv.acme.1001", {}, OPEN)
        assert result.violations == ("ACTION_NOT_ALLOWED",), (rule, name)


def test_an_unknown_action_name_is_refused() -> None:
    result = static_precheck("R1", "DeleteEverything", "inv.acme.1001", {}, OPEN)
    assert result.violations == ("ACTION_NOT_ALLOWED",)


def test_a_parameter_the_route_does_not_have_is_refused() -> None:
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {"amount": 5}, OPEN)
    assert result.violations == ("PARAM_UNKNOWN",)
    result = static_precheck("R1", "NO_ACTION", "inv.acme.1001", {"reason": "x"}, OPEN)
    assert result.violations == ("PARAM_UNKNOWN",)


def test_a_parameter_the_review_sets_is_not_proposable() -> None:
    for key in ("confirmSend", "draft_approved_by", "subject", "body"):
        result = static_precheck("R2", "OpenSupplierQuery", "sup.acme.1", {key: "x"}, OPEN)
        assert result.violations == ("PARAM_NOT_PROPOSABLE",), key
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {"exception_id": "x"}, OPEN)
    assert result.violations == ("PARAM_NOT_PROPOSABLE",)


def test_a_parameter_of_the_wrong_kind_is_refused() -> None:
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {"reason": 5}, OPEN)
    assert result.violations == ("PARAM_KIND",)
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {"reason": "  "}, OPEN)
    assert result.ok


def test_a_missing_target_is_refused() -> None:
    gone = TargetState(exists=False, on_hold=False, approved=False)
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {}, gone)
    assert result.violations == ("TARGET_MISSING",)


def test_the_target_must_be_of_the_type_the_action_acts_on() -> None:
    result = static_precheck("R1", "HoldInvoice", "po.acme.9", {}, OPEN)
    assert result.violations == ("TARGET_TYPE",)
    result = static_precheck("R5", "ApprovePurchaseOrder", "inv.acme.1001", {}, OPEN)
    assert result.violations == ("TARGET_TYPE",)
    result = static_precheck("R2", "OpenSupplierQuery", "inv.acme.1001", {}, OPEN)
    assert result.violations == ("TARGET_TYPE",)


def test_a_hold_on_an_invoice_already_on_hold_is_refused() -> None:
    held = TargetState(exists=True, on_hold=True, approved=False)
    result = static_precheck("R1", "HoldInvoice", "inv.acme.1001", {}, held)
    assert result.violations == ("STATE_ON_HOLD",)


def test_an_approve_of_an_approved_purchase_order_is_refused() -> None:
    approved = TargetState(exists=True, on_hold=False, approved=True)
    result = static_precheck("R5", "ApprovePurchaseOrder", "po.acme.9", {}, approved)
    assert result.violations == ("STATE_APPROVED",)


def test_no_action_and_dismiss_need_only_an_existing_subject() -> None:
    for name in sorted(CONTROL):
        assert static_precheck("R5", name, "po.acme.9", {}, OPEN).ok, name
        gone = TargetState(exists=False, on_hold=False, approved=False)
        assert static_precheck("R5", name, "po.acme.9", {}, gone).violations == (
            "TARGET_MISSING",
        ), name


def test_violations_are_fixed_codes_and_all_are_reported() -> None:
    gone = TargetState(exists=False, on_hold=True, approved=True)
    result = static_precheck("R1", "ApprovePurchaseOrder", "po.acme.9", {"x": 1}, gone)
    assert not result.ok
    allowed_codes = {
        "ACTION_NOT_ALLOWED",
        "PARAM_UNKNOWN",
        "PARAM_NOT_PROPOSABLE",
        "PARAM_KIND",
        "TARGET_MISSING",
        "TARGET_TYPE",
        "STATE_ON_HOLD",
        "STATE_APPROVED",
    }
    assert set(result.violations) <= allowed_codes
    assert "ACTION_NOT_ALLOWED" in result.violations
    assert "TARGET_MISSING" in result.violations
