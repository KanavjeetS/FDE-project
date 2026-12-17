"""Unit tests of the R7 spec: order without an approved requisition (Phase 4, task 4.12).

PHASE_4_PLAN section 3.8 and L23 (simulated log: requisitions linked by purchase_order_id).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r7 import SPEC
from ct_logic.types import RunContext

C_AT = datetime(2018, 8, 1, 10, tzinfo=UTC)
BEFORE = datetime(2018, 7, 31, 10, tzinfo=UTC)
AFTER = datetime(2018, 8, 4, 10, tzinfo=UTC)


def _row(**changes: Any) -> dict[str, Any]:
    """One row of r7_requisition.sql. BPI defaults: requisition created the day before the PO."""
    row: dict[str, Any] = {
        "item_id": "poi.bpi.R7-B",
        "po_id": "po.bpi.R7-B",
        "supplier_id": "sup.bpi.S1",
        "src_system": "bpi",
        "net_value_eur": Decimal("1000.00"),
        "c_at": C_AT,
        "c_event": "evt.bpi.R7-B.1",
        "pr_id": "pr.bpi.R7-B",
        "pr_created_at": BEFORE,
        "pr_status": "APPROVED",
        "sim_visible": 0,
        "sim_approved_at_c": 0,
        "sim_rejected": 0,
        "sim_after_c": 0,
        "sim_first_created_at": None,
        "sim_pr_ids": [],
    }
    row.update(changes)
    return row


def _sim(**changes: Any) -> dict[str, Any]:
    """A simulated item: requisitions are found through the purchase order."""
    base: dict[str, Any] = {
        "item_id": "poi.sim.SIM-E",
        "po_id": "po.sim.SIM-E",
        "src_system": "sim",
        "pr_id": None,
        "pr_created_at": None,
        "pr_status": None,
        "sim_pr_ids": ["pr.sim.SIM-E"],
        "sim_visible": 1,
        "sim_approved_at_c": 0,
        "sim_rejected": 1,
        "sim_after_c": 0,
        "sim_first_created_at": BEFORE,
    }
    base.update(changes)
    return _row(**base)


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R7"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "r7_requisition.sql"


@pytest.mark.parametrize(
    ("row", "expected_state"),
    [
        (_row(pr_id=None, pr_created_at=None, pr_status=None), "NONE"),
        (_row(pr_created_at=datetime(2018, 9, 1, tzinfo=UTC)), "NONE"),
        (_row(pr_status="REJECTED"), "REJECTED"),
        (_row(pr_created_at=AFTER), "AFTER_PO"),
        (_row(), "OK"),
    ],
)
def test_bpi_requisition_state(ctx: RunContext, row: dict[str, Any], expected_state: str) -> None:
    cand = SPEC.to_candidate(row, ctx)
    assert cand.inputs["pr_state"] == expected_state
    assert cand.inputs["c_visible"] is True


@pytest.mark.parametrize(
    ("row", "expected_state"),
    [
        (_sim(sim_visible=0, sim_rejected=0, sim_pr_ids=[], sim_first_created_at=None), "NONE"),
        (_sim(sim_approved_at_c=1, sim_rejected=0), "OK"),
        (_sim(sim_rejected=1), "REJECTED"),
        (_sim(sim_rejected=0, sim_after_c=1, sim_first_created_at=AFTER), "AFTER_PO"),
        (_sim(sim_rejected=0, sim_after_c=0), "NOT_APPROVED"),
    ],
)
def test_simulated_requisition_state(
    ctx: RunContext, row: dict[str, Any], expected_state: str
) -> None:
    assert SPEC.to_candidate(row, ctx).inputs["pr_state"] == expected_state


def test_missing_requisition_is_low_and_evidence_is_the_po_time(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(pr_id=None, pr_created_at=None, pr_status=None), ctx)
    decision = ReferenceEngine().decide("R7", cand.inputs)
    assert (decision.severity, decision.reason) == ("LOW", "NO_REQUISITION")
    assert cand.evidence_at == C_AT
    assert cand.value_at_risk_eur == Decimal("1000.00")


def test_requisition_created_after_the_po_is_medium_with_the_later_time(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(pr_created_at=AFTER), ctx)
    decision = ReferenceEngine().decide("R7", cand.inputs)
    assert (decision.severity, decision.reason) == ("MEDIUM", "CREATED_AFTER_PO")
    assert cand.evidence_at == AFTER
    assert cand.evidence["pr_id"] == "pr.bpi.R7-B"


def test_rejected_requisition_is_high(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(pr_status="REJECTED"), ctx)
    decision = ReferenceEngine().decide("R7", cand.inputs)
    assert (decision.severity, decision.reason) == ("HIGH", "REJECTED")
    assert cand.evidence_at == C_AT


def test_an_approved_requisition_does_not_fire(ctx: RunContext) -> None:
    decision = ReferenceEngine().decide("R7", SPEC.to_candidate(_row(), ctx).inputs)
    assert decision.fire is False
    assert decision.reason == "APPROVED_REQUISITION"


def test_simulated_evidence_lists_the_requisitions(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_sim(), ctx)
    assert cand.evidence == {"pr_ids": ["pr.sim.SIM-E"]}
    assert cand.item_id == "poi.sim.SIM-E"


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_row(), ctx)
    assert set(cand.features) <= set(cand.feature_sources)
