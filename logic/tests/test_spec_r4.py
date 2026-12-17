"""Unit tests of the R4 spec: PO after invoice (Phase 4, task 4.12; PHASE_4_PLAN section 3.5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r4 import SPEC
from ct_logic.types import RunContext

C_AT = datetime(2018, 6, 13, 10, tzinfo=UTC)


def _row(**changes: Any) -> dict[str, Any]:
    """One row of r4_po_after_invoice.sql: R4-A, invoice on 06-01 at 10:00, PO created 06-13."""
    row: dict[str, Any] = {
        "item_id": "poi.bpi.R4-A",
        "po_id": "po.bpi.R4-A",
        "supplier_id": "sup.bpi.S1",
        "net_value_eur": Decimal("10500.00"),
        "c_at": C_AT,
        "c_event": "evt.bpi.R4-A.1",
        "r4_ev_at": datetime(2018, 6, 1, 10, tzinfo=UTC),
        "r4_ev_ref": "evt.bpi.R4-A.2",
        "r4_ev_tsq": "OK",
    }
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R4"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "r4_po_after_invoice.sql"


def test_inputs_for_an_invoice_twelve_days_before_the_po(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert cand.inputs == {
        "c_visible": True,
        "evidence_before_c": True,
        "evidence_ts_ok": True,
        "days_before": 12,
    }
    assert cand.value_at_risk_eur == Decimal("10500.00")
    assert cand.evidence_at == C_AT
    assert cand.evidence == {"evidence_ref": "evt.bpi.R4-A.2", "c_event": "evt.bpi.R4-A.1"}
    assert cand.recommended_action == "OpenSupplierQuery"
    assert cand.recommended_target == "sup.bpi.S1"


def test_days_are_whole_days_rounded_down(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(r4_ev_at=C_AT - timedelta(days=6, hours=23)), ctx)
    assert cand.inputs["days_before"] == 6


def test_an_invoice_at_the_po_time_is_not_before(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(r4_ev_at=C_AT), ctx)
    assert cand.inputs["evidence_before_c"] is False
    assert cand.inputs["days_before"] == 0


def test_an_invoice_after_the_po_is_not_before(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(r4_ev_at=C_AT + timedelta(hours=1)), ctx)
    assert cand.inputs["evidence_before_c"] is False


def test_a_non_ok_evidence_event_is_routed_to_dq1(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(r4_ev_tsq="PRE_2018"), ctx)
    assert cand.inputs["evidence_ts_ok"] is False


def test_an_invoice_without_an_event_is_not_trusted(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(r4_ev_tsq=None), ctx)
    assert cand.inputs["evidence_ts_ok"] is False


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"r4_ev_at": C_AT - timedelta(days=0, hours=1)}, ("LOW", "INVOICE_BEFORE_PO")),
        ({"r4_ev_at": C_AT - timedelta(days=6, hours=23)}, ("LOW", "INVOICE_BEFORE_PO")),
        ({"r4_ev_at": C_AT - timedelta(days=7)}, ("MEDIUM", "INVOICE_BEFORE_PO")),
        ({"r4_ev_at": C_AT - timedelta(days=29, hours=23)}, ("MEDIUM", "INVOICE_BEFORE_PO")),
        ({"r4_ev_at": C_AT - timedelta(days=30)}, ("HIGH", "INVOICE_BEFORE_PO")),
        ({"r4_ev_tsq": "FUTURE"}, ("NONE", "ROUTED_TO_DQ1")),
        ({"r4_ev_at": C_AT + timedelta(hours=1)}, ("NONE", "PO_FIRST")),
    ],
)
def test_reference_table_bands_as_section_3_5(
    ctx: RunContext, changes: dict[str, Any], expected: tuple[str, str]
) -> None:
    cand = SPEC.to_candidate(_row(**changes), ctx)
    decision = ReferenceEngine().decide("R4", cand.inputs)
    assert (decision.severity, decision.reason) == expected
