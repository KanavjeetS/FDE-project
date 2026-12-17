"""Unit tests of the DQ1 spec: data quality (Phase 4, task 4.13; PHASE_4_PLAN section 3.10).

Two kinds of rows come from dq1_quality.sql: EVENT_TS (subject po_item) and REUSED_ID (subject
invoice, simulated source invoice ids shared by more than one row).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.dq1 import SPEC
from ct_logic.types import RunContext

PRE = datetime(1948, 1, 26, tzinfo=UTC)
TIED = datetime(2018, 2, 10, 9, tzinfo=UTC)
FUTURE = datetime(2020, 2, 1, tzinfo=UTC)


def _event(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": "EVENT_TS",
        "subject_key": "poi.bpi.DQ-A",
        "item_id": "poi.bpi.DQ-A",
        "po_id": "po.bpi.DQ-A",
        "supplier_id": "sup.bpi.S1",
        "net_value_eur": Decimal("500.00"),
        "pre2018_first_at": None,
        "future_first_at": None,
        "tied_first_at": None,
        "bad_event_ids": ["evt.bpi.DQ-A.1"],
        "bad_event_count": 1,
        "invoice_id": None,
        "amount_eur": None,
        "posted_at": None,
        "source_id": None,
    }
    row.update(changes)
    return row


def _reused(**changes: Any) -> dict[str, Any]:
    row = _event(
        kind="REUSED_ID",
        subject_key="inv.sim.FXI9.SIM-R1",  # gitleaks:allow (fake invoice key, not a credential)
        item_id="poi.sim.SIM-R1",
        po_id="po.sim.SIM-R1",
        supplier_id="sup.sim.SIM1",
        invoice_id="inv.sim.FXI9.SIM-R1",
        amount_eur=Decimal("500.00"),
        posted_at=datetime(2018, 3, 10, 10, tzinfo=UTC),
        source_id="FXI9",
    )
    row.update(changes)
    return row


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "DQ1"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "dq1_quality.sql"


def test_params_carry_only_the_clock(ctx: RunContext) -> None:
    assert SPEC.params(ctx) == {"as_of": ctx.as_of}


def test_pre_2018_event_is_low(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_event(pre2018_first_at=PRE), ctx)
    assert cand.inputs == {"kind": "EVENT_TS", "worst_quality": "PRE_2018"}
    assert (cand.subject_type, cand.subject_key) == ("po_item", "poi.bpi.DQ-A")
    assert cand.evidence_at == PRE
    assert cand.value_at_risk_eur == Decimal("500.00")
    assert cand.evidence == {"event_ids": ["evt.bpi.DQ-A.1"], "event_count": 1}


def test_the_worst_visible_quality_wins(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_event(pre2018_first_at=PRE, tied_first_at=TIED), ctx)
    assert cand.inputs["worst_quality"] == "PRE_2018"
    cand = SPEC.to_candidate(_event(future_first_at=FUTURE, tied_first_at=TIED), ctx)
    assert cand.inputs["worst_quality"] == "TIED"


def test_a_future_event_is_not_visible_before_its_time(ctx: RunContext) -> None:
    before_2020 = replace(ctx, as_of=datetime(2019, 1, 1, tzinfo=UTC))
    cand = SPEC.to_candidate(_event(future_first_at=FUTURE), before_2020)
    decision = ReferenceEngine().decide("DQ1", cand.inputs)
    assert decision.fire is False
    assert decision.reason == "OK"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"pre2018_first_at": PRE}, ("LOW", "TS_PRE_2018")),
        ({"future_first_at": FUTURE}, ("LOW", "TS_FUTURE")),
        ({"tied_first_at": TIED}, ("LOW", "TS_TIED")),
    ],
)
def test_event_timestamp_reasons(
    ctx: RunContext, changes: dict[str, Any], expected: tuple[str, str]
) -> None:
    ctx_all = replace(ctx, as_of=datetime(2020, 6, 1, tzinfo=UTC))
    cand = SPEC.to_candidate(_event(**changes), ctx_all)
    decision = ReferenceEngine().decide("DQ1", cand.inputs)
    assert (decision.severity, decision.reason) == expected


def test_reused_source_id_is_on_the_invoice(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_reused(), ctx)
    assert cand.inputs == {"kind": "REUSED_ID", "worst_quality": ""}
    assert (cand.subject_type, cand.subject_key) == ("invoice", "inv.sim.FXI9.SIM-R1")
    assert cand.item_id == "poi.sim.SIM-R1"
    assert cand.value_at_risk_eur == Decimal("500.00")
    assert cand.evidence_at == datetime(2018, 3, 10, 10, tzinfo=UTC)
    assert cand.evidence == {"source_id": "FXI9"}
    decision = ReferenceEngine().decide("DQ1", cand.inputs)
    assert (decision.severity, decision.reason) == ("MEDIUM", "REUSED_SOURCE_ID")


def test_an_event_row_with_nothing_visible_does_not_fire(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_event(), ctx)
    assert cand.inputs["worst_quality"] == ""
    assert ReferenceEngine().decide("DQ1", cand.inputs).fire is False


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    for row in (_event(pre2018_first_at=PRE), _reused()):
        cand = SPEC.to_candidate(row, ctx)
        assert set(cand.features) <= set(cand.feature_sources)
