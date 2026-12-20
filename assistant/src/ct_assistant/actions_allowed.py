"""Which actions the assistant may propose, for which rule, and the static pre-check (PHASE_7_PLAN
D7, D8). Pure: no database, no network, and no import of ct_actions (gate G7.8).

RULE_ACTIONS is the recommended_action of each rule's spec (logic/src/ct_logic/specs/*.py); a test
reads those specs and compares. ROUTE_SPECS mirrors ct_actions.api._ROUTES field for field (target
type, ERP name rule, parameter kinds); a test compares it with the real table. The assistant names
an action and its parameters; the action service still decides everything else (authority, state,
the live ERPNext check) when a person approves.

Parameter kinds, as the action service reads them: `text!` a non-blank string (required); `text` a
string or null; `number` a number, not a boolean, or null; `bool` a boolean or null; `bool?` a
boolean, null or absent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class AssistantAction(StrEnum):
    """What the assistant may name in `proposed_action.type` (D7). Release and raise are absent."""

    HOLD_INVOICE = "HoldInvoice"
    OPEN_SUPPLIER_QUERY = "OpenSupplierQuery"
    APPROVE_PURCHASE_ORDER = "ApprovePurchaseOrder"
    NO_ACTION = "NO_ACTION"
    DISMISS = "DISMISS"


# The recommended_action of each rule, from its spec. A rule with none recommends nothing.
RULE_ACTIONS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "R1": frozenset({"HoldInvoice"}),
        "R2": frozenset({"OpenSupplierQuery"}),
        "R3": frozenset({"HoldInvoice"}),
        "R4": frozenset({"OpenSupplierQuery"}),
        "R5": frozenset({"ApprovePurchaseOrder"}),
        "R6": frozenset({"OpenSupplierQuery"}),
        "R7": frozenset(),
        "R8": frozenset(),
        "DQ1": frozenset(),
    }
)

_CONTROLS: Final = frozenset({AssistantAction.NO_ACTION, AssistantAction.DISMISS})


@dataclass(frozen=True)
class RouteSpec:
    """One route of ct_actions.api._ROUTES, as the assistant mirrors it."""

    target_type: str
    erp_name_required: bool
    params: Mapping[str, str]


# Mirror of ct_actions.api._ROUTES for the three actions the assistant may propose.
ROUTE_SPECS: Final[Mapping[str, RouteSpec]] = MappingProxyType(
    {
        "HoldInvoice": RouteSpec(
            "Invoice", True, MappingProxyType({"reason": "text", "exception_id": "text"})
        ),
        "ApprovePurchaseOrder": RouteSpec(
            "PurchaseOrder", True, MappingProxyType({"comment": "text"})
        ),
        "OpenSupplierQuery": RouteSpec(
            "Supplier",
            False,
            MappingProxyType(
                {
                    "subject": "text",
                    "body": "text",
                    "draft_approved_by": "text",
                    "confirmSend": "bool?",
                }
            ),
        ),
    }
)

# The parameters the model may name. Everything else on a route is set by the review at approval
# (the subject and body come from the approved draft, confirmSend only from a click on Send).
PROPOSABLE_PARAMS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "HoldInvoice": frozenset({"reason"}),
        "ApprovePurchaseOrder": frozenset({"comment"}),
        "OpenSupplierQuery": frozenset(),
    }
)

# The ontology key prefix each action acts on (inv., po., sup.).
_TARGET_PREFIX: Final[Mapping[str, str]] = MappingProxyType(
    {
        "HoldInvoice": "inv.",
        "ApprovePurchaseOrder": "po.",
        "OpenSupplierQuery": "sup.",
    }
)


def allowed_actions(rule_id: str) -> frozenset[AssistantAction]:
    """The actions the assistant may propose for a rule: its recommended action and the controls."""
    if rule_id not in RULE_ACTIONS:
        raise ValueError(f"unknown rule {rule_id!r}")
    named = frozenset(AssistantAction(name) for name in RULE_ACTIONS[rule_id])
    return named | _CONTROLS


@dataclass(frozen=True)
class TargetState:
    """What the database says about the subject of a proposal (read by the caller)."""

    exists: bool
    on_hold: bool
    approved: bool


@dataclass(frozen=True)
class PreCheck:
    ok: bool
    violations: tuple[str, ...]


def _valid(kind: str, value: object) -> bool:
    if kind == "text!":
        return isinstance(value, str) and value.strip() != ""
    if kind == "text":
        return value is None or isinstance(value, str)
    if kind == "bool":
        return value is None or isinstance(value, bool)
    if kind == "bool?":
        return value is None or isinstance(value, bool)
    if kind == "number":
        return value is None or (isinstance(value, int | float) and not isinstance(value, bool))
    return False


def static_precheck(
    rule_id: str,
    action_type: str,
    target_key: str,
    params: Mapping[str, object],
    target: TargetState,
) -> PreCheck:
    """Check a proposal against the rule, the route and the target snapshot (D8). Fixed codes only.

    Codes: ACTION_NOT_ALLOWED, TARGET_MISSING, TARGET_TYPE, STATE_ON_HOLD, STATE_APPROVED,
    PARAM_UNKNOWN (not on the route), PARAM_NOT_PROPOSABLE (on the route, set by the review), and
    PARAM_KIND (wrong kind). Every violation found is reported; nothing is repaired here.
    """
    try:
        action = AssistantAction(action_type)
    except ValueError:
        return PreCheck(False, ("ACTION_NOT_ALLOWED",))

    violations: list[str] = []
    if rule_id not in RULE_ACTIONS or action not in allowed_actions(rule_id):
        violations.append("ACTION_NOT_ALLOWED")
    if not target.exists:
        violations.append("TARGET_MISSING")
    elif action.value in _TARGET_PREFIX and not target_key.startswith(_TARGET_PREFIX[action.value]):
        violations.append("TARGET_TYPE")
    elif action is AssistantAction.HOLD_INVOICE and target.on_hold:
        violations.append("STATE_ON_HOLD")
    elif action is AssistantAction.APPROVE_PURCHASE_ORDER and target.approved:
        violations.append("STATE_APPROVED")

    route = ROUTE_SPECS.get(action.value)
    proposable = PROPOSABLE_PARAMS.get(action.value, frozenset())
    for key, value in params.items():
        if route is None or key not in route.params:
            violations.append("PARAM_UNKNOWN")
        elif key not in proposable:
            violations.append("PARAM_NOT_PROPOSABLE")
        elif not _valid(route.params[key], value):
            violations.append("PARAM_KIND")
    return PreCheck(not violations, tuple(violations))
