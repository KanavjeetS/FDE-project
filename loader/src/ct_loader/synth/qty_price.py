"""Synthetic generator B1: quantity and unit price of every PO item, and goods-receipt quantities.

Task 3.9, spec §2.4. The pure core (split, gr_split) is unit-tested without a database. generate()
reads ont.po_item (every source) and ont.goods_receipt (bpi), and writes the synthetic columns with
apply_updates. Every value is a pure function of the seed and the row key (spec §0 rule 1).

Quantity and price: quantity * unit price == net value exactly, and the unit price is at least
EUR 0.50 whenever quantity > 1. The goods-receipt quantities split the item quantity over the item's
receipts in (posted_at, id) order; the BPI receipt value is cumulative and is not used.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from itertools import batched, groupby
from typing import Final, cast

import psycopg

from ct_loader.build_ont.types import TYPE_NAME
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import GenResult, OutputHash, apply_updates, draw, stream
from ct_loader.upsert import hash_row

NAME: Final[str] = "qty_price"
VERSION: Final[str] = "1"
MAX_QTY: Final[int] = 500
MIN_UNIT_CENTS: Final[int] = 50
SEARCH: Final[int] = 50
CHUNK: Final[int] = 50_000
CENT: Final[Decimal] = Decimal("0.01")

ITEM_COLUMNS: Final[tuple[str, ...]] = ("quantity", "unit_price_eur")
RECEIPT_COLUMNS: Final[tuple[str, ...]] = ("quantity",)
ITEM_SQL: Final[str] = "SELECT i.* FROM ont.po_item AS i ORDER BY i.id"
RECEIPT_SQL: Final[str] = (
    "SELECT g.*, i.net_value_eur AS syn_net_value_eur "
    "FROM ont.goods_receipt AS g JOIN ont.po_item AS i ON i.id = g.po_item_id "
    "WHERE g._src_system = 'bpi' ORDER BY g.po_item_id, g.posted_at, g.id"
)


def _cents(net: Decimal) -> int:
    """The net value in whole cents. More than two decimal places is an error."""
    scaled = net.scaleb(2)
    if scaled != scaled.to_integral_value():
        raise ValueError("a net value has more than two decimal places")
    return int(scaled)


def split(net: Decimal, u: float) -> tuple[int, Decimal]:
    """(quantity, unit price) of one item with net value `net`; quantity * price == net exactly.

    A net of zero or less gives one unit at the net value. Otherwise the quantity is the first
    divisor of the cents near a log-uniform target (searched in both directions, at most SEARCH
    steps away), and the unit price is at least EUR 0.50 whenever the quantity is above one.
    """
    cents = _cents(net)
    if cents <= 0:
        return 1, net
    qmax = max(1, min(MAX_QTY, cents // MIN_UNIT_CENTS))
    target = min(qmax, max(1, round(math.exp(u * math.log(qmax)))))
    for distance in range(SEARCH + 1):
        candidates = (target - distance, target + distance) if distance else (target,)
        for candidate in candidates:
            if 1 <= candidate <= qmax and cents % candidate == 0:
                return candidate, (Decimal(cents // candidate) / 100).quantize(CENT)
    return 1, (Decimal(cents) / 100).quantize(CENT)


def gr_split(q: int, n: int) -> list[int]:
    """Divide quantity q over n receipts: q // n each, and the first q % n get one more."""
    if n < 1:
        raise ValueError("a goods-receipt split needs at least one receipt")
    if q < 0:
        raise ValueError("a quantity must not be negative")
    base, extra = divmod(q, n)
    return [base + 1 if index < extra else base for index in range(n)]


def _plus(total: TableCounts, more: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=total.inserted + more.inserted,
        updated=total.updated + more.updated,
        unchanged=total.unchanged + more.unchanged,
    )


def _hashed(
    row: Mapping[str, object], table: str, values: Mapping[str, object]
) -> dict[str, object]:
    """The values to write, plus the _ont_hash of the whole row with those values."""
    full = {**row, **values}
    return {**values, "_ont_hash": hash_row(TYPE_NAME[table], full)}


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write po_item quantity and unit price, then goods_receipt quantity, in one transaction."""
    params: dict[str, object] = {
        "max_qty": MAX_QTY,
        "min_unit_cents": MIN_UNIT_CENTS,
        "search": SEARCH,
    }
    out = OutputHash()
    out.add("_params", params)
    items = TableCounts(inserted=0, updated=0, unchanged=0)
    receipts = TableCounts(inserted=0, updated=0, unchanged=0)
    nonpositive_items = 0
    nonpositive_receipts = 0
    rows_out = 0
    with conn.transaction():
        cur = conn.cursor()
        pending: list[tuple[str, Mapping[str, object]]] = []
        for chunk in batched(
            stream(lambda: conn.cursor(name="syn_qty_items"), ITEM_SQL, {}), CHUNK
        ):
            for row in chunk:
                item_id = str(row["id"])
                net = cast(Decimal, row["net_value_eur"])
                quantity, price = split(net, draw(seed, NAME, VERSION, item_id))
                if net <= 0:
                    nonpositive_items += 1
                values: dict[str, object] = {"quantity": quantity, "unit_price_eur": price}
                out.add(item_id, values)
                pending.append((item_id, _hashed(row, "po_item", values)))
                rows_out += 1
            items = _plus(
                items,
                apply_updates(
                    cur,
                    table="ont.po_item",
                    columns=ITEM_COLUMNS,
                    rows=pending,
                    load_id=load_id,
                    loaded_at=loaded_at,
                ),
            )
            pending.clear()

        pending_receipts: list[tuple[str, Mapping[str, object]]] = []
        receipt_rows = stream(lambda: conn.cursor(name="syn_qty_receipts"), RECEIPT_SQL, {})
        for item_id, group in groupby(receipt_rows, key=lambda row: str(row["po_item_id"])):
            members = list(group)
            net = cast(Decimal, members[0]["syn_net_value_eur"])
            quantity, _ = split(net, draw(seed, NAME, VERSION, item_id))
            parts = gr_split(quantity, len(members))
            for member, part in zip(members, parts, strict=True):
                if part <= 0:
                    nonpositive_receipts += 1
                receipt_id = str(member["id"])
                values = {"quantity": part}
                out.add(receipt_id, values)
                pending_receipts.append((receipt_id, _hashed(member, "goods_receipt", values)))
                rows_out += 1
            if len(pending_receipts) >= CHUNK:
                receipts = _plus(
                    receipts,
                    apply_updates(
                        cur,
                        table="ont.goods_receipt",
                        columns=RECEIPT_COLUMNS,
                        rows=pending_receipts,
                        load_id=load_id,
                        loaded_at=loaded_at,
                    ),
                )
                pending_receipts.clear()
        receipts = _plus(
            receipts,
            apply_updates(
                cur,
                table="ont.goods_receipt",
                columns=RECEIPT_COLUMNS,
                rows=pending_receipts,
                load_id=load_id,
                loaded_at=loaded_at,
            ),
        )

    counts: dict[str, TableCounts] = {"ont.po_item": items, "ont.goods_receipt": receipts}
    run_params: dict[str, object] = {
        **params,
        "nonpositive_items": nonpositive_items,
        "nonpositive_receipts": nonpositive_receipts,
    }
    return GenResult(
        name=NAME,
        version=VERSION,
        counts=counts,
        rows_out=rows_out,
        output_sha256=out.hexdigest(),
        params=run_params,
    )
