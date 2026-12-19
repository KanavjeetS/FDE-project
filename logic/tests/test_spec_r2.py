"""Unit tests of the R2 spec: paid before goods receipt (Phase 4, task 4.12; PLAN section 3.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r2 import SPEC
from ct_logic.types import RunContext

T_CLEAR = datetime(2018, 4, 5, 10, tzinfo=UTC)
T_GR = datetime(2018, 4, 10, 10, tzinfo=UTC)


def _row(**changes: Any) -> dict[str, Any]:
    """One row of r2_paid_before_gr.sql: R2-A, paid on 04-05, received on 04-10, 3000.00."""
    row: dict[str, Any] = {
        "item_id": "poi.bpi.R2-A",
        "po_id": "po.bpi.R2-A",
        "supplier_id": "sup.bpi.S1",
        "flow_type": "THREE_WAY_INV_BEFORE_GR",
        "item_type": "Standard",
        "net_value_eur": Decimal("3000.00"),
        "value_eur": Decimal("3000.00"),
        "clear_first_at": T_CLEAR,
        "clear_first_ref": "evt.bpi.R2-A.4",
        "gr_first_at": T_GR,
        "gr_id": "gr.bpi.R2-A.1",
    }
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R2"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "r2_paid_before_gr.sql"


def test_inputs_and_value_for_a_payment_before_receipt(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert cand.inputs == {
        "clear_visible": True,
        "flow_type": "THREE_WAY_INV_BEFORE_GR",
        "is_service": False,
        "clear_before_gr": True,
        "value_cents": 300000,
    }
    assert cand.value_at_risk_eur == Decimal("3000.00")
    assert cand.evidence_at == T_CLEAR
    assert cand.evidence == {"clear_ref": "evt.bpi.R2-A.4", "gr_id": "gr.bpi.R2-A.1"}
    assert cand.recommended_action == "OpenSupplierQuery"
    assert cand.recommended_target == "sup.bpi.S1"


def test_a_receipt_that_is_not_visible_yet_counts_as_later(ctx: RunContext) -> None:
    later = replace(ctx, as_of=datetime(2018, 4, 6, tzinfo=UTC))
    cand = SPEC.to_candidate(_row(), later)
    assert cand.inputs["clear_before_gr"] is True
    assert cand.evidence["gr_id"] is None


def test_a_receipt_visible_before_the_payment_is_not_a_hit(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(gr_first_at=datetime(2018, 4, 1, tzinfo=UTC)), ctx)
    assert cand.inputs["clear_before_gr"] is False


def test_same_timestamp_is_not_before(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(gr_first_at=T_CLEAR), ctx)
    assert cand.inputs["clear_before_gr"] is False


def test_a_service_item_is_flagged(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(item_type="Service"), ctx)
    assert cand.inputs["is_service"] is True


def test_an_item_without_material_is_not_a_service(ctx: RunContext) -> None:
    # item_facts.item_type is NULL when the PO item has no material (PLAN 3.3:
    # is_service = coalesce(item_type = 'Service', false)); the row must not fail.
    cand = SPEC.to_candidate(_row(item_type=None), ctx)
    assert cand.inputs["is_service"] is False
    decision = ReferenceEngine().decide("R2", cand.inputs)
    assert (decision.severity, decision.reason) == ("MEDIUM", "PAID_BEFORE_GR")


def test_value_is_the_query_value_in_cents(ctx: RunContext) -> None:
    # The query has already fallen back to the net value when no invoice is visible.
    cand = SPEC.to_candidate(_row(value_eur=Decimal("999.10")), ctx)
    assert cand.inputs["value_cents"] == 99910
    assert cand.value_at_risk_eur == Decimal("999.10")


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("999.99", ("LOW", "PAID_BEFORE_GR")),
        ("1000.00", ("MEDIUM", "PAID_BEFORE_GR")),
        ("10000.00", ("HIGH", "PAID_BEFORE_GR")),
    ],
)
def test_severity_bands_of_the_reference_table(
    ctx: RunContext, value: str, expected: tuple[str, str]
) -> None:
    cand = SPEC.to_candidate(_row(value_eur=Decimal(value)), ctx)
    decision = ReferenceEngine().decide("R2", cand.inputs)
    assert (decision.severity, decision.reason) == expected


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"clear_first_at": None, "clear_first_ref": None}, ("NONE", "NO_CLEARING")),
        ({"flow_type": "TWO_WAY"}, ("NONE", "SKIPPED_FLOW")),
        ({"item_type": "Service"}, ("NONE", "SERVICE_ITEM")),
        ({"gr_first_at": T_CLEAR}, ("NONE", "RECEIPT_FIRST")),
    ],
)
def test_reference_table_skips_as_section_3_3(
    ctx: RunContext, changes: dict[str, Any], expected: tuple[str, str]
) -> None:
    cand = SPEC.to_candidate(_row(**changes), ctx)
    decision = ReferenceEngine().decide("R2", cand.inputs)
    assert (decision.severity, decision.reason) == expected
    assert decision.fire is False
