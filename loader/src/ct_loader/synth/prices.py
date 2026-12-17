"""Price changes (Phase 3, task 3.9, generator B6; spec §2.4 row B6). Runs after B1.

For each BPI Change Price event: the unit price before it is the previous cumulative net worth
divided by the item quantity (the item's unit price when there is no previous event), and the unit
price after it is its own net worth divided by the quantity. Where the two are equal the after price
is invented from the before price, by a seeded change of at least one cent.

Writes: ont.process_event.price_before_eur and price_after_eur. Neither is in _ont_hash
(ProcessEvent price columns are not bridged), so the hash of the row is unchanged by these writes.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final, NamedTuple

import psycopg

from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    draw,
    stream,
)
from ct_loader.upsert import hash_row

NAME: Final[str] = "prices"
VERSION: Final[str] = "1"
CENT: Final[Decimal] = Decimal("0.01")
INVENTED_SLOTS: Final[int] = 5
INVENTED_FALLBACK: Final[float] = 0.05

# Every BPI Change Price event with the item it touches. The previous net worth is the one of the
# latest earlier event of the same case, by (occurred_at, event_id), which is what LAG gives.
PRICE_SQL: Final[str] = """
WITH ordered AS (
    SELECT e.event_id, e.activity, e.net_worth_eur,
           LAG(e.net_worth_eur) OVER (
               PARTITION BY e.case_id ORDER BY e.occurred_at, e.event_id
           ) AS prev_net
    FROM stg.bpi_event AS e
)
SELECT pe.*,
       o.prev_net,
       o.net_worth_eur AS net_eur,
       poi.quantity AS item_quantity,
       poi.unit_price_eur AS item_unit_price
FROM ordered AS o
JOIN ont.process_event AS pe
  ON pe._src_system = 'bpi' AND pe._src_record_id = o.event_id
JOIN ont.event_object AS eo
  ON eo.event_id = pe.id AND eo.qualifier = 'item'
JOIN ont.po_item AS poi
  ON poi.id = eo.object_key
WHERE o.activity = 'Change Price'
ORDER BY pe.id
"""


class PricePair(NamedTuple):
    before: Decimal
    after: Decimal
    invented: bool
    no_prev: bool


def money(value: Decimal) -> Decimal:
    """Round to cents, half to even."""
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def _invented_change(seed: str, event_key: str) -> float:
    """d = -0.10 + 0.30 * u over slots 0-4, the first d with |d| >= 0.01; else 0.05."""
    for slot in range(INVENTED_SLOTS):
        change = -0.10 + 0.30 * draw(seed, NAME, VERSION, event_key, slot)
        if abs(change) >= 0.01:
            return change
    return INVENTED_FALLBACK


def price_pair(
    seed: str,
    event_key: str,
    *,
    quantity: int,
    p: Decimal,
    prev_net: Decimal | None,
    net: Decimal,
) -> PricePair:
    """The before and after unit price of one Change Price event (spec §2.4 B6)."""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    per_unit = Decimal(quantity)
    before = p if prev_net is None else money(prev_net / per_unit)
    after = money(net / per_unit)
    invented = after == before
    if invented:
        change = Decimal(repr(_invented_change(seed, event_key)))
        after = money(before * (Decimal(1) + change))
    return PricePair(before=before, after=after, invented=invented, no_prev=prev_net is None)


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write the before and after prices of every BPI Change Price event (one transaction)."""
    invented = 0
    no_prev = 0
    no_net = 0
    output = OutputHash()

    def updates() -> Iterator[tuple[str, dict[str, object]]]:
        nonlocal invented, no_prev, no_net
        for row in stream(lambda: conn.cursor(name=f"{NAME}_pe"), PRICE_SQL, {}):
            event = str(row["id"])
            net = row["net_eur"]
            if net is None:
                no_net += 1
                continue
            quantity = row["item_quantity"]
            unit = row["item_unit_price"]
            if quantity is None or unit is None:
                raise SynthError("po_item quantity or unit price is missing: run qty_price first")
            prev = row["prev_net"]
            pair = price_pair(
                seed,
                event,
                quantity=int(str(quantity)),
                p=Decimal(str(unit)),
                prev_net=None if prev is None else Decimal(str(prev)),
                net=Decimal(str(net)),
            )
            invented += int(pair.invented)
            no_prev += int(pair.no_prev)
            values: dict[str, object] = {
                "price_before_eur": pair.before,
                "price_after_eur": pair.after,
                "_ont_hash": hash_row("ProcessEvent", row),
            }
            output.add(
                event,
                {"price_before_eur": str(pair.before), "price_after_eur": str(pair.after)},
            )
            yield event, values

    with conn.transaction(), conn.cursor() as cur:
        counts: TableCounts = apply_updates(
            cur,
            table="ont.process_event",
            columns=("price_before_eur", "price_after_eur"),
            rows=updates(),
            load_id=load_id,
            loaded_at=loaded_at,
        )
    params: dict[str, object] = {"invented": invented, "no_prev": no_prev, "no_net": no_net}
    output.add("_params", params)
    return GenResult(
        name=NAME,
        version=VERSION,
        counts={"ont.process_event": counts},
        rows_out=counts.inserted + counts.updated + counts.unchanged,
        output_sha256=output.hexdigest(),
        params=params,
    )
