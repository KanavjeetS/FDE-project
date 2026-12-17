"""Unit tests of the R1 spec: three-way match (Phase 4, task 4.12; PHASE_4_PLAN section 3.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r1 import SPEC
from ct_logic.types import RunContext

T_GR = datetime(2018, 3, 5, 10, tzinfo=UTC)
T_INV = datetime(2018, 3, 6, 10, tzinfo=UTC)


def _row(**changes: Any) -> dict[str, Any]:
    """One row of r1_match.sql as psycopg returns it: R1-C, invoice 1500.00, receipt 1300.00."""
    row: dict[str, Any] = {
        "item_id": "poi.bpi.R1-C",
        "po_id": "po.bpi.R1-C",
        "supplier_id": "sup.bpi.S1",
        "src_system": "bpi",
        "flow_type": "THREE_WAY_INV_AFTER_GR",
        "net_value_eur": Decimal("1300.00"),
        "inv_sum": Decimal("1500.00"),
        "n_inv": 1,
        "n_gr": 1,
        "receipt_eur": Decimal("1300.00"),
        "last_inv_at": T_INV,
        "last_gr_at": T_GR,
        "invoice_ids": ["inv.bpi.R1-C.1"],
        "gr_ids": ["gr.bpi.R1-C.1"],
        "target_invoice_id": "inv.bpi.R1-C.1",
    }
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R1"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "r1_match.sql"


def test_params_carry_only_the_clock(ctx: RunContext) -> None:
    assert SPEC.params(ctx) == {"as_of": ctx.as_of}


def test_gap_is_compared_in_cents_with_the_tolerance_removed(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert cand.inputs == {
        "flow_type": "THREE_WAY_INV_AFTER_GR",
        "n_inv": 1,
        "n_gr": 1,
        "missing_goods_rule": False,
        "excess_cents": 19900,
        "abs_gap_cents": 20000,
    }
    assert (cand.rule_id, cand.subject_type, cand.subject_key) == ("R1", "po_item", "poi.bpi.R1-C")
    assert (cand.item_id, cand.po_id, cand.supplier_id) == (
        "poi.bpi.R1-C",
        "po.bpi.R1-C",
        "sup.bpi.S1",
    )


def test_a_gap_of_exactly_the_tolerance_is_not_an_excess(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(inv_sum=Decimal("1301.00"), receipt_eur=Decimal("1300.00")), ctx)
    assert cand.inputs["abs_gap_cents"] == 100
    assert cand.inputs["excess_cents"] == 0


def test_value_at_risk_is_the_absolute_gap(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(inv_sum=Decimal("1000.00"), receipt_eur=Decimal("1200.00")), ctx)
    assert cand.value_at_risk_eur == Decimal("200.00")


def test_open_invoice_gets_a_hold_and_evidence_is_the_latest_document(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert cand.recommended_action == "HoldInvoice"
    assert cand.recommended_target == "inv.bpi.R1-C.1"
    assert cand.evidence_at == T_INV
    assert cand.evidence == {"invoice_ids": ["inv.bpi.R1-C.1"], "gr_ids": ["gr.bpi.R1-C.1"]}


def test_no_open_invoice_means_no_action(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(target_invoice_id=None), ctx)
    assert cand.recommended_action is None
    assert cand.recommended_target is None


def test_missing_goods_on_simulated_log_uses_the_invoice_total(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(
        _row(
            item_id="poi.sim.SIM-H",
            src_system="sim",
            n_gr=0,
            receipt_eur=Decimal("130.00"),
            net_value_eur=Decimal("130.00"),
            inv_sum=Decimal("130.00"),
            last_gr_at=None,
            gr_ids=[],
        ),
        ctx,
    )
    assert cand.inputs["missing_goods_rule"] is True
    assert cand.inputs["n_gr"] == 0
    assert cand.value_at_risk_eur == Decimal("130.00")


def test_evidence_time_ignores_a_missing_document(ctx: RunContext) -> None:
    assert SPEC.to_candidate(_row(last_gr_at=None), ctx).evidence_at == T_INV
    assert SPEC.to_candidate(_row(last_inv_at=None), ctx).evidence_at == T_GR


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"inv_sum": Decimal("1101.01"), "receipt_eur": Decimal("1100.00")}, ("LOW", "GAP")),
        (
            {"inv_sum": Decimal("1000.00"), "receipt_eur": Decimal("1000.00")},
            ("NONE", "WITHIN_TOLERANCE"),
        ),
        ({"n_gr": 0, "gr_ids": [], "last_gr_at": None}, ("NONE", "AWAITING_GR")),
        (
            {"n_gr": 0, "gr_ids": [], "last_gr_at": None, "src_system": "sim"},
            ("HIGH", "MISSING_GOODS"),
        ),
        ({"flow_type": "TWO_WAY"}, ("NONE", "SKIPPED_FLOW")),
        ({"n_inv": 0}, ("NONE", "NO_INVOICE")),
    ],
)
def test_reference_table_decides_as_section_3_2(
    ctx: RunContext, changes: dict[str, Any], expected: tuple[str, str]
) -> None:
    cand = SPEC.to_candidate(_row(**changes), ctx)
    decision = ReferenceEngine().decide("R1", cand.inputs)
    assert (decision.severity, decision.reason) == expected
    assert decision.fire is (expected[0] != "NONE")
