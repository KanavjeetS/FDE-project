"""The Python twin of the nine decision tables (Phase 4, task 4.5; PHASE_4_PLAN §3, L13).

Each rule is an ordered chain of checks in the row order of PHASE_4_PLAN §3.2 to §3.10; the first
row that holds decides (hit policy "first"). CI runs the Zen tables and this twin on the same
cases, so an edit that makes them drift is caught.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from ct_logic.types import Decision, InputValue, RuleId

Severity = Literal["NONE", "LOW", "MEDIUM", "HIGH"]
TWO_WAY_OR_CONSIGNMENT: Final = ("TWO_WAY", "CONSIGNMENT")


def _no(reason: str) -> Decision:
    return Decision(fire=False, severity="NONE", reason=reason)


def _fire(severity: Severity, reason: str) -> Decision:
    return Decision(fire=True, severity=severity, reason=reason)


def _r1(
    flow_type: str,
    n_inv: int,
    n_gr: int,
    missing_goods_rule: bool,
    abs_gap_cents: int,
    excess_cents: int,
) -> Decision:
    if n_inv <= 0:
        return _no("NO_INVOICE")
    if flow_type in TWO_WAY_OR_CONSIGNMENT:
        return _no("SKIPPED_FLOW")
    if n_gr <= 0 and missing_goods_rule:
        return _fire("HIGH", "MISSING_GOODS")
    if n_gr <= 0:
        return _no("AWAITING_GR")
    if excess_cents <= 0:
        return _no("WITHIN_TOLERANCE")
    if abs_gap_cents >= 100000:
        return _fire("HIGH", "GAP")
    if abs_gap_cents >= 10000:
        return _fire("MEDIUM", "GAP")
    return _fire("LOW", "GAP")


def _r2(
    clear_visible: bool,
    flow_type: str,
    is_service: bool,
    clear_before_gr: bool,
    value_cents: int,
) -> Decision:
    if not clear_visible:
        return _no("NO_CLEARING")
    if flow_type in TWO_WAY_OR_CONSIGNMENT:
        return _no("SKIPPED_FLOW")
    if is_service:
        return _no("SERVICE_ITEM")
    if not clear_before_gr:
        return _no("RECEIPT_FIRST")
    if value_cents >= 1000000:
        return _fire("HIGH", "PAID_BEFORE_GR")
    if value_cents >= 100000:
        return _fire("MEDIUM", "PAID_BEFORE_GR")
    return _fire("LOW", "PAID_BEFORE_GR")


def _r3(basis: str, resolve_entities: bool, number_exact: bool, amount_exact: bool) -> Decision:
    if basis == "ENTITY" and not resolve_entities:
        return _no("ENTITY_NOT_RESOLVED")
    if number_exact and amount_exact:
        return _fire("HIGH", "EXACT")
    return _fire("MEDIUM", "FUZZY")


def _r4(
    c_visible: bool,
    evidence_before_c: bool,
    evidence_ts_ok: bool,
    days_before: int,
) -> Decision:
    if not c_visible:
        return _no("PO_NOT_YET")
    if not evidence_before_c:
        return _no("PO_FIRST")
    if not evidence_ts_ok:
        return _no("ROUTED_TO_DQ1")
    if days_before >= 30:
        return _fire("HIGH", "INVOICE_BEFORE_PO")
    if days_before >= 7:
        return _fire("MEDIUM", "INVOICE_BEFORE_PO")
    return _fire("LOW", "INVOICE_BEFORE_PO")


def _r5(
    approver_missing: bool,
    approver_system: bool,
    over_cents: int,
    split_pair: bool,
) -> Decision:
    if approver_missing:
        return _fire("HIGH", "NO_APPROVER")
    if approver_system:
        return _fire("HIGH", "SYSTEM_APPROVER")
    if over_cents >= 1000000:
        return _fire("HIGH", "OVER_LIMIT")
    if over_cents >= 100000:
        return _fire("MEDIUM", "OVER_LIMIT")
    if over_cents > 0:
        return _fire("LOW", "OVER_LIMIT")
    if split_pair:
        return _fire("MEDIUM", "SPLIT")
    return _no("WITHIN_LIMIT")


def _r6(excess_cents: int, max_impact_cents: int) -> Decision:
    if excess_cents <= 0:
        return _no("WITHIN_TOLERANCE")
    if max_impact_cents >= 100000:
        return _fire("HIGH", "PRICE_UP_AFTER_APPROVAL")
    if max_impact_cents >= 10000:
        return _fire("MEDIUM", "PRICE_UP_AFTER_APPROVAL")
    return _fire("LOW", "PRICE_UP_AFTER_APPROVAL")


def _r7(c_visible: bool, pr_state: str) -> Decision:
    if not c_visible:
        return _no("PO_NOT_YET")
    if pr_state == "OK":
        return _no("APPROVED_REQUISITION")
    if pr_state == "REJECTED":
        return _fire("HIGH", "REJECTED")
    if pr_state == "AFTER_PO":
        return _fire("MEDIUM", "CREATED_AFTER_PO")
    if pr_state == "NOT_APPROVED":
        return _fire("MEDIUM", "NOT_APPROVED")
    if pr_state == "NONE":
        return _fire("LOW", "NO_REQUISITION")
    return _no("UNKNOWN_STATE")


def _r8(late_days: int) -> Decision:
    if late_days <= 0:
        return _no("ON_TIME")
    if late_days >= 30:
        return _fire("HIGH", "PAID_LATE")
    if late_days >= 7:
        return _fire("MEDIUM", "PAID_LATE")
    return _fire("LOW", "PAID_LATE")


def _dq1(kind: str, worst_quality: str) -> Decision:
    if kind == "REUSED_ID":
        return _fire("MEDIUM", "REUSED_SOURCE_ID")
    if worst_quality == "PRE_2018":
        return _fire("LOW", "TS_PRE_2018")
    if worst_quality == "FUTURE":
        return _fire("LOW", "TS_FUTURE")
    if worst_quality == "TIED":
        return _fire("LOW", "TS_TIED")
    return _no("OK")


@dataclass(frozen=True)
class _Table:
    decide: Callable[..., Decision]
    inputs: Mapping[str, type]


_TABLES: Final[Mapping[RuleId, _Table]] = {
    "R1": _Table(
        _r1,
        {
            "flow_type": str,
            "n_inv": int,
            "n_gr": int,
            "missing_goods_rule": bool,
            "abs_gap_cents": int,
            "excess_cents": int,
        },
    ),
    "R2": _Table(
        _r2,
        {
            "clear_visible": bool,
            "flow_type": str,
            "is_service": bool,
            "clear_before_gr": bool,
            "value_cents": int,
        },
    ),
    "R3": _Table(
        _r3,
        {
            "basis": str,
            "resolve_entities": bool,
            "number_exact": bool,
            "amount_exact": bool,
        },
    ),
    "R4": _Table(
        _r4,
        {
            "c_visible": bool,
            "evidence_before_c": bool,
            "evidence_ts_ok": bool,
            "days_before": int,
        },
    ),
    "R5": _Table(
        _r5,
        {
            "approver_missing": bool,
            "approver_system": bool,
            "over_cents": int,
            "split_pair": bool,
        },
    ),
    "R6": _Table(_r6, {"excess_cents": int, "max_impact_cents": int}),
    "R7": _Table(_r7, {"c_visible": bool, "pr_state": str}),
    "R8": _Table(_r8, {"late_days": int}),
    "DQ1": _Table(_dq1, {"kind": str, "worst_quality": str}),
}


class ReferenceEngine:
    """The nine tables in Python. Same interface as the Zen engine (engine.py)."""

    name = "reference"

    def decide(self, rule_id: RuleId, inputs: Mapping[str, InputValue]) -> Decision:
        table = _TABLES[rule_id]  # an unknown rule is a KeyError
        values: dict[str, Any] = {}
        for field, kind in table.inputs.items():
            value = inputs[field]  # a missing input is a KeyError naming it
            if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
                raise TypeError(f"{rule_id} input {field!r} must be {kind.__name__}")
            values[field] = value
        return table.decide(**values)
