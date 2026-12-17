"""Unit tests of the R5 spec: approval limit and split purchase orders (Phase 4, task 4.14).

PHASE_4_PLAN section 3.6 and L22. The subject is the purchase order.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r5 import SPEC
from ct_logic.types import RunContext

C_AT = datetime(2018, 3, 15, 10, tzinfo=UTC)


def _po(**changes: Any) -> dict[str, Any]:
    """One row of r5_approval.sql: R5-A, total 10000.01 approved by BUY (limit 10000.00)."""
    row: dict[str, Any] = {
        "po_id": "po.bpi.R5-A",
        "supplier_id": "sup.bpi.S1",
        "approved_by_id": "emp.bpi.BUY",
        "approver_system": False,
        "approval_limit_eur": Decimal("10000.00"),
        "grand_total_eur": Decimal("10000.01"),
        "order_date": date(2018, 3, 15),
        "po_c_at": C_AT,
        "partner_id": None,
        "partner_total_eur": None,
        "partner_limit_eur": None,
    }
    row.update(changes)
    return row


def _decide(ctx: RunContext, row: dict[str, Any]) -> tuple[str, str]:
    cand = SPEC.to_candidate(row, ctx)
    decision = ReferenceEngine().decide("R5", cand.inputs)
    return decision.severity, decision.reason


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R5"
    assert SPEC.subject_type == "purchase_order"
    assert SPEC.sql_file == "r5_approval.sql"


def test_params_carry_the_split_window(ctx: RunContext) -> None:
    assert SPEC.params(ctx) == {"as_of": ctx.as_of, "split_window_days": 7}


def test_a_hundredth_over_the_limit_is_low_with_the_excess(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_po(), ctx)
    assert cand.inputs == {
        "approver_missing": False,
        "approver_system": False,
        "over_cents": 1,
        "split_pair": False,
    }
    assert _decide(ctx, _po()) == ("LOW", "OVER_LIMIT")
    assert cand.value_at_risk_eur == Decimal("0.01")
    assert cand.evidence_at == C_AT
    assert cand.recommended_action == "ApprovePurchaseOrder"
    assert cand.recommended_target == "po.bpi.R5-A"


def test_exactly_at_the_limit_is_within(ctx: RunContext) -> None:
    row = _po(grand_total_eur=Decimal("10000.00"))
    assert _decide(ctx, row) == ("NONE", "WITHIN_LIMIT")


def test_no_limit_never_fires(ctx: RunContext) -> None:
    row = _po(approval_limit_eur=None, grand_total_eur=Decimal("99999.00"))
    assert SPEC.to_candidate(row, ctx).inputs["over_cents"] == 0
    assert _decide(ctx, row) == ("NONE", "WITHIN_LIMIT")


@pytest.mark.parametrize(
    ("total", "severity"),
    [("25000.00", "HIGH"), ("20000.00", "HIGH"), ("10000.00", "NONE")],
)
def test_over_limit_bands(ctx: RunContext, total: str, severity: str) -> None:
    row = _po(grand_total_eur=Decimal(total), approval_limit_eur=Decimal("10000.00"))
    assert _decide(ctx, row)[0] == severity
    assert SPEC.to_candidate(row, ctx).inputs["over_cents"] == round(
        (Decimal(total) - Decimal("10000.00")) * 100
    )


def test_over_limit_value_is_the_excess(ctx: RunContext) -> None:
    row = _po(grand_total_eur=Decimal("25000.00"))
    cand = SPEC.to_candidate(row, ctx)
    assert cand.value_at_risk_eur == Decimal("15000.00")
    assert _decide(ctx, row) == ("HIGH", "OVER_LIMIT")


def test_missing_approver_is_high_and_the_value_is_the_total(ctx: RunContext) -> None:
    row = _po(approved_by_id=None, approval_limit_eur=None, grand_total_eur=Decimal("10800.00"))
    cand = SPEC.to_candidate(row, ctx)
    assert cand.inputs["approver_missing"] is True
    assert _decide(ctx, row) == ("HIGH", "NO_APPROVER")
    assert cand.value_at_risk_eur == Decimal("10800.00")


def test_system_approver_is_high(ctx: RunContext) -> None:
    row = _po(approver_system=True, grand_total_eur=Decimal("11500.00"))
    cand = SPEC.to_candidate(row, ctx)
    assert _decide(ctx, row) == ("HIGH", "SYSTEM_APPROVER")
    assert cand.value_at_risk_eur == Decimal("11500.00")


def test_split_pair_is_medium_with_the_combined_excess(ctx: RunContext) -> None:
    row = _po(
        po_id="po.bpi.R5-P2",
        approved_by_id="emp.bpi.BUY",
        grand_total_eur=Decimal("8000.00"),
        approval_limit_eur=Decimal("10000.00"),
        partner_id="po.bpi.R5-P1",
        partner_total_eur=Decimal("9000.00"),
        partner_limit_eur=Decimal("10000.00"),
    )
    cand = SPEC.to_candidate(row, ctx)
    assert cand.inputs["split_pair"] is True
    assert cand.inputs["over_cents"] == 0
    assert _decide(ctx, row) == ("MEDIUM", "SPLIT")
    assert cand.value_at_risk_eur == Decimal("7000.00")
    assert cand.evidence["partner_id"] == "po.bpi.R5-P1"


def test_an_over_limit_order_is_reported_as_over_not_split(ctx: RunContext) -> None:
    row = _po(
        grand_total_eur=Decimal("9000.00"),
        partner_id="po.bpi.X",
        partner_total_eur=Decimal("9000.00"),
        partner_limit_eur=Decimal("10000.00"),
        approval_limit_eur=Decimal("8000.00"),
    )
    cand = SPEC.to_candidate(row, ctx)
    # An excess of 1000.00 EUR (100000 cents) is MEDIUM (section 3.6); the split is not used.
    assert _decide(ctx, row) == ("MEDIUM", "OVER_LIMIT")
    assert cand.value_at_risk_eur == Decimal("1000.00")


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_po(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)
    assert cand.feature_sources["approval_limit_eur"] == ("employee", "approval_limit_eur")
