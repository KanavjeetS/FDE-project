"""Unit tests of the R8 spec: paid after the due date (Phase 4, task 4.13; PLAN section 3.9)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r8 import SPEC
from ct_logic.types import RunContext

CLEARED = datetime(2018, 6, 1, 0, 30, tzinfo=UTC)


def _row(**changes: Any) -> dict[str, Any]:
    """One row of r8_late_payment.sql: invoice 4800.00 due 31 May, paid 1 June at 00:30 UTC."""
    row: dict[str, Any] = {
        "invoice_id": "inv.bpi.R8-B.1",
        "po_item_id": "poi.bpi.R8-B",
        "po_id": "po.bpi.R8-B",
        "supplier_id": "sup.bpi.S1",
        "amount_eur": Decimal("4800.00"),
        "due_date": date(2018, 5, 31),
        "late_days": 1,
        "evidence_at": CLEARED,
        "payment_ids": ["pay.bpi.R8-B.1"],
    }
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R8"
    assert SPEC.subject_type == "invoice"
    assert SPEC.sql_file == "r8_late_payment.sql"


def test_inputs_value_and_evidence(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert cand.inputs == {"late_days": 1}
    assert (cand.subject_type, cand.subject_key) == ("invoice", "inv.bpi.R8-B.1")
    assert cand.item_id == "poi.bpi.R8-B"
    assert cand.value_at_risk_eur == Decimal("4800.00")
    assert cand.evidence_at == CLEARED
    assert cand.evidence == {"payment_ids": ["pay.bpi.R8-B.1"], "due_date": "2018-05-31"}
    assert cand.recommended_action is None


@pytest.mark.parametrize(
    ("late_days", "expected"),
    [
        (-3, ("NONE", "ON_TIME")),
        (0, ("NONE", "ON_TIME")),
        (1, ("LOW", "PAID_LATE")),
        (6, ("LOW", "PAID_LATE")),
        (7, ("MEDIUM", "PAID_LATE")),
        (29, ("MEDIUM", "PAID_LATE")),
        (30, ("HIGH", "PAID_LATE")),
    ],
)
def test_reference_table_bands_as_section_3_9(
    ctx: RunContext, late_days: int, expected: tuple[str, str]
) -> None:
    cand = SPEC.to_candidate(_row(late_days=late_days), ctx)
    decision = ReferenceEngine().decide("R8", cand.inputs)
    assert (decision.severity, decision.reason) == expected


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)
    assert cand.feature_sources["due_date"] == ("invoice", "due_date")
    assert cand.feature_sources["late_days"] == ("payment", "cleared_at")
