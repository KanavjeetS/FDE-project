"""Synthetic generator B2: promised delivery dates of BPI PO items (task 3.9, spec §2.4).

Calibration (SQL): per spend area, the median lead time in days from the first Create Purchase
Order Item event to the first Record Goods Receipt event, over BPI three-way items with a lead of
0 to 365 days. Areas with fewer than 30 items, and items without an area, use the global median.
Medians are rounded to 0.1 day and stored in the run's params.

Core (pure): promised(base, median, u) = base + max(1, round(median * exp(0.6 * z))) days, where
z is the normal quantile of the draw u, so the spread is lognormal with sigma 0.6.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import batched
from statistics import NormalDist
from typing import Final, cast

import psycopg

from ct_loader.build_ont.types import TYPE_NAME
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    Cursor,
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    draw,
    stream,
)
from ct_loader.upsert import hash_row

NAME: Final[str] = "promised"
VERSION: Final[str] = "1"
SIGMA: Final[float] = 0.6
MIN_AREA_ITEMS: Final[int] = 30
LEAD_MIN: Final[int] = 0
LEAD_MAX: Final[int] = 365
CHUNK: Final[int] = 50_000
COLUMNS: Final[tuple[str, ...]] = ("promised_date",)

# Each statement is one literal: the first Create Purchase Order Item and first Record Goods Receipt
# per case are taken by (occurred_at, event_id), so every run reads the same events.
AREA_SQL: Final[str] = """
WITH po_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.occurred_at
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Create Purchase Order Item'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), gr_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.occurred_at
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Record Goods Receipt'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), leads AS (
    SELECT i.spend_area AS spend_area,
           (gr.occurred_at AT TIME ZONE 'UTC')::date
               - (po.occurred_at AT TIME ZONE 'UTC')::date AS lead_days
    FROM ont.po_item AS i
    JOIN po_ev AS po ON po.case_id = i._src_record_id
    JOIN gr_ev AS gr ON gr.case_id = i._src_record_id
    WHERE i._src_system = 'bpi'
      AND i.flow_type IN ('THREE_WAY_INV_AFTER_GR', 'THREE_WAY_INV_BEFORE_GR')
)
SELECT spend_area, count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days)
FROM leads
WHERE spend_area IS NOT NULL AND lead_days BETWEEN 0 AND 365
GROUP BY spend_area
ORDER BY spend_area
"""
GLOBAL_SQL: Final[str] = """
WITH po_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.occurred_at
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Create Purchase Order Item'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), gr_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.occurred_at
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Record Goods Receipt'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), leads AS (
    SELECT (gr.occurred_at AT TIME ZONE 'UTC')::date
               - (po.occurred_at AT TIME ZONE 'UTC')::date AS lead_days
    FROM ont.po_item AS i
    JOIN po_ev AS po ON po.case_id = i._src_record_id
    JOIN gr_ev AS gr ON gr.case_id = i._src_record_id
    WHERE i._src_system = 'bpi'
      AND i.flow_type IN ('THREE_WAY_INV_AFTER_GR', 'THREE_WAY_INV_BEFORE_GR')
)
SELECT count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days)
FROM leads
WHERE lead_days BETWEEN 0 AND 365
"""
# Every BPI item with its base date: the earliest Create Purchase Order Item event (UTC date), and
# the purchase order's order date as the fallback.
ITEM_SQL: Final[str] = """
WITH po_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.occurred_at
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Create Purchase Order Item'
    ORDER BY e.case_id, e.occurred_at, e.event_id
)
SELECT i.*,
       (po_ev.occurred_at AT TIME ZONE 'UTC')::date AS syn_base_date,
       po.order_date AS syn_order_date
FROM ont.po_item AS i
JOIN ont.purchase_order AS po ON po.id = i.purchase_order_id
LEFT JOIN po_ev ON po_ev.case_id = i._src_record_id
WHERE i._src_system = 'bpi'
ORDER BY i.id
"""


def round_tenth(value: float) -> Decimal:
    """A median rounded half-up to 0.1 day, from the shortest decimal form of the float."""
    return Decimal(repr(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Calibration:
    """Medians in days: one per area with enough items, and the global median."""

    global_median: Decimal
    area_medians: Mapping[str, Decimal]

    def median_for(self, spend_area: str | None) -> Decimal:
        if spend_area is None:
            return self.global_median
        return self.area_medians.get(spend_area, self.global_median)

    def as_params(self) -> dict[str, object]:
        return {
            "global_median": str(self.global_median),
            "area_medians": {
                area: str(self.area_medians[area]) for area in sorted(self.area_medians)
            },
            "min_area_items": MIN_AREA_ITEMS,
            "lead_days": [LEAD_MIN, LEAD_MAX],
            "sigma": str(SIGMA),
        }


def promised_days(median: float, u: float) -> int:
    """Days after the base date: max(1, round(median * exp(SIGMA * z))), z the quantile of u."""
    point = min(max(u, 1e-12), 1 - 1e-12)
    z = NormalDist().inv_cdf(point)
    return max(1, round(median * math.exp(SIGMA * z)))


def promised(base: date, median: float, u: float) -> date:
    """The promised delivery date: at least one day after the base date."""
    return base + timedelta(days=promised_days(median, u))


def calibrate(cur: Cursor) -> Calibration:
    """Read the medians from stg and ont (two statements, the caller holds the transaction)."""
    cur.execute(GLOBAL_SQL)
    global_row = cast(tuple[int, float | None], cur.fetchone())
    if global_row[0] == 0 or global_row[1] is None:
        raise SynthError("no three-way item has a lead time between 0 and 365 days")
    global_median = round_tenth(global_row[1])
    cur.execute(AREA_SQL)
    areas: dict[str, Decimal] = {}
    for spend_area, count, median in cast(list[tuple[str, int, float]], cur.fetchall()):
        if count >= MIN_AREA_ITEMS:
            areas[spend_area] = round_tenth(median)
    return Calibration(global_median=global_median, area_medians=areas)


def _plus(total: TableCounts, more: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=total.inserted + more.inserted,
        updated=total.updated + more.updated,
        unchanged=total.unchanged + more.unchanged,
    )


def _hashed(row: Mapping[str, object], values: Mapping[str, object]) -> dict[str, object]:
    full = {**row, **values}
    return {**values, "_ont_hash": hash_row(TYPE_NAME["po_item"], full)}


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write po_item.promised_date for every BPI item, in one transaction."""
    with conn.transaction():
        cur = conn.cursor()
        calibration = calibrate(cur)
        params = calibration.as_params()
        out = OutputHash()
        out.add("_params", params)
        total = TableCounts(inserted=0, updated=0, unchanged=0)
        rows_out = 0
        for chunk in batched(
            stream(lambda: conn.cursor(name="syn_promised_items"), ITEM_SQL, {}), CHUNK
        ):
            pending: list[tuple[str, Mapping[str, object]]] = []
            for row in chunk:
                item_id = str(row["id"])
                base = row["syn_base_date"]
                if base is None:
                    base = row["syn_order_date"]
                if not isinstance(base, date):
                    raise SynthError("a PO item has neither a create event nor an order date")
                median = calibration.median_for(cast(str | None, row["spend_area"]))
                due = promised(base, float(median), draw(seed, NAME, VERSION, item_id))
                values: dict[str, object] = {"promised_date": due}
                out.add(item_id, values)
                pending.append((item_id, _hashed(row, values)))
                rows_out += 1
            total = _plus(
                total,
                apply_updates(
                    cur,
                    table="ont.po_item",
                    columns=COLUMNS,
                    rows=pending,
                    load_id=load_id,
                    loaded_at=loaded_at,
                ),
            )
    return GenResult(
        name=NAME,
        version=VERSION,
        counts={"ont.po_item": total},
        rows_out=rows_out,
        output_sha256=out.hexdigest(),
        params=params,
    )
