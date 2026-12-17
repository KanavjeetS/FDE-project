"""R6 price raised after approval (PHASE_4_PLAN section 3.7).

Subject: the purchase order item. The query returns, per item, the price-change events that
qualify (the arrays are parallel, one entry per event). The impact of each event is
(after - before) x quantity, in cents. The largest impact decides; a tie takes the earliest event,
then the smaller event id. Value at risk: the sum of the positive impacts.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final

from ct_logic.canon import cents, money
from ct_logic.specs._common import as_list, as_quantity, as_text, as_when
from ct_logic.types import Candidate, RunContext


@dataclass(frozen=True)
class _Event:
    event_id: str
    at: datetime
    before: Decimal
    after: Decimal
    impact_cents: int


class _R6:
    rule_id: Final = "R6"
    subject_type: Final = "po_item"
    sql_file: Final = "r6_price_change.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of, "act_price_change": list(ctx.activities["price_change"])}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        quantity = as_quantity(row["quantity"])
        events = _events(row, quantity)
        if not events:
            raise ValueError("R6 rows carry at least one qualifying price change")
        largest = min(events, key=lambda e: (-e.impact_cents, e.at, e.event_id))
        positive = sum(e.impact_cents for e in events if e.impact_cents > 0)
        item_id = as_text(row["item_id"])
        supplier_id = as_text(row["supplier_id"])
        return Candidate(
            rule_id="R6",
            subject_type="po_item",
            subject_key=item_id,
            item_id=item_id,
            po_id=as_text(row["po_id"]),
            supplier_id=supplier_id,
            inputs={
                "excess_cents": largest.impact_cents - ctx.tolerance_cents,
                "max_impact_cents": largest.impact_cents,
            },
            features={"quantity": quantity},
            feature_sources={"quantity": ("po_item", "quantity")},
            evidence={
                "events": [
                    {"id": e.event_id, "before": money(e.before), "after": money(e.after)}
                    for e in sorted(events, key=lambda e: (e.at, e.event_id))
                ],
            },
            evidence_at=largest.at,
            value_at_risk_eur=Decimal(positive) / 100,
            recommended_action="OpenSupplierQuery",
            recommended_target=supplier_id,
        )


def _events(row: Mapping[str, object], quantity: Decimal) -> list[_Event]:
    ids = as_list(row["event_ids"])
    times = _times(row["occurred_ats"])
    befores = _amounts(row["before"])
    afters = _amounts(row["after"])
    if not (len(ids) == len(times) == len(befores) == len(afters)):
        raise ValueError("R6 event arrays are not parallel")
    return [
        _Event(
            event_id=event_id,
            at=at,
            before=before,
            after=after,
            impact_cents=cents((after - before) * quantity),
        )
        for event_id, at, before, after in zip(ids, times, befores, afters, strict=True)
    ]


def _times(value: object) -> list[datetime]:
    if not isinstance(value, list):
        raise TypeError("R6 occurred_ats must be an array")
    times: list[datetime] = []
    for item in value:
        when = as_when(item)
        if when is None:
            raise ValueError("R6 event without a timestamp")
        times.append(when)
    return times


def _amounts(value: object) -> list[Decimal]:
    if not isinstance(value, list):
        raise TypeError("R6 prices must be an array")
    return [as_quantity(item) for item in value]


SPEC = _R6()
