"""Unit tests of the R6 spec: price raised after approval (Phase 4, task 4.14; PHASE_4_PLAN 3.7).

The query returns, per item, the price-change events that qualify (arrays, one entry per event).
The impact of each event and the maximum are computed in Python in cents (money through cents()).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_logic.reference import ReferenceEngine
from ct_logic.specs.r6 import SPEC
from ct_logic.types import RunContext

T1 = datetime(2018, 3, 4, 10, tzinfo=UTC)
T2 = datetime(2018, 3, 4, 12, tzinfo=UTC)


def _item(events: list[tuple[str, datetime, str, str]], quantity: int = 1) -> dict[str, Any]:
    """events: (event id, occurred at, price before, price after)."""
    return {
        "item_id": "poi.bpi.R6-A",
        "po_id": "po.bpi.R6-A",
        "supplier_id": "sup.bpi.S1",
        "quantity": quantity,
        "event_ids": [event[0] for event in events],
        "occurred_ats": [event[1] for event in events],
        "before": [Decimal(event[2]) for event in events],
        "after": [Decimal(event[3]) for event in events],
    }


def test_spec_metadata() -> None:
    assert SPEC.rule_id == "R6"
    assert SPEC.subject_type == "po_item"
    assert SPEC.sql_file == "r6_price_change.sql"


def test_params_name_the_price_change_activities(ctx: RunContext) -> None:
    params = SPEC.params(ctx)
    assert params["as_of"] == ctx.as_of
    assert params["act_price_change"] == list(ctx.activities["price_change"])


def test_a_price_rise_of_thirty_euro_is_low(ctx: RunContext) -> None:
    row = _item([("evt.bpi.R6-A.2", T1, "20.00", "23.00")], quantity=10)
    cand = SPEC.to_candidate(row, ctx)
    assert cand.inputs == {"excess_cents": 2900, "max_impact_cents": 3000}
    assert cand.value_at_risk_eur == Decimal("30.00")
    assert cand.evidence_at == T1
    assert cand.recommended_action == "OpenSupplierQuery"
    assert cand.recommended_target == "sup.bpi.S1"
    assert ReferenceEngine().decide("R6", cand.inputs).severity == "LOW"


def test_the_largest_impact_is_the_evidence(ctx: RunContext) -> None:
    row = _item(
        [("evt.bpi.R6-A.2", T1, "60.00", "61.01"), ("evt.bpi.R6-A.3", T2, "61.01", "400.00")],
        quantity=1,
    )
    cand = SPEC.to_candidate(row, ctx)
    assert cand.inputs["max_impact_cents"] == 33899
    assert cand.evidence_at == T2
    # Value at risk is the sum of the positive impacts: 1.01 + 338.99.
    assert cand.value_at_risk_eur == Decimal("340.00")


def test_a_price_decrease_never_fires(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_item([("evt.bpi.R6-A.2", T1, "70.00", "63.00")]), ctx)
    assert cand.inputs["max_impact_cents"] == -700
    assert ReferenceEngine().decide("R6", cand.inputs).fire is False


def test_a_rise_of_exactly_the_tolerance_is_within(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_item([("evt.bpi.R6-A.2", T1, "50.00", "51.00")]), ctx)
    assert cand.inputs["excess_cents"] == 0
    assert ReferenceEngine().decide("R6", cand.inputs).fire is False


@pytest.mark.parametrize(
    ("after", "severity"),
    [("401.00", "LOW"), ("460.00", "MEDIUM"), ("640.00", "HIGH")],
)
def test_impact_bands(ctx: RunContext, after: str, severity: str) -> None:
    # quantity 5: impact = 5 x (after - 400.00): 5.00 EUR LOW, 300.00 EUR MEDIUM, 1200.00 EUR HIGH.
    cand = SPEC.to_candidate(
        _item([("evt.bpi.R6-A.2", T1, "400.00", after)], quantity=5),
        ctx,
    )
    assert ReferenceEngine().decide("R6", cand.inputs).severity == severity


def test_a_tie_takes_the_earliest_event(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(
        _item([("evt.bpi.R6-A.9", T2, "20.00", "23.00"), ("evt.bpi.R6-A.2", T1, "20.00", "23.00")]),
        ctx,
    )
    assert cand.evidence_at == T1
    assert cand.evidence["events"][0]["id"] == "evt.bpi.R6-A.2"


def test_evidence_lists_each_qualifying_event_with_its_prices(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_item([("evt.bpi.R6-A.2", T1, "20.00", "23.00")]), ctx)
    assert cand.evidence == {
        "events": [{"id": "evt.bpi.R6-A.2", "before": "20.00", "after": "23.00"}],
    }


def test_every_feature_has_a_source(ctx: RunContext) -> None:
    cand = SPEC.to_candidate(_item([("evt.bpi.R6-A.2", T1, "20.00", "23.00")]), ctx)
    assert set(cand.features) <= set(cand.feature_sources)
