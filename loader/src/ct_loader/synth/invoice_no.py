"""Synthetic generator B3: supplier invoice numbers of BPI invoices (task 3.9, spec §2.4).

Per supplier, one number format is chosen by the seed, and the numbers run upward from a seeded
start in posting order. Each invoice takes the next number and advances the counter by
1 + int(u * 3), so numbers are strictly increasing. An invoice whose previous invoice on the same
PO item (by posted_at, id) is CANCELLED reuses that invoice's number and advances nothing (a
re-posting). The year in the formats is the two-digit UTC year of the invoice's own posting.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from itertools import groupby
from typing import Final, NamedTuple, cast

import psycopg

from ct_loader.build_ont.types import TYPE_NAME
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import GenResult, OutputHash, apply_updates, draw, pick, stream
from ct_loader.upsert import hash_row

NAME: Final[str] = "invoice_no"
VERSION: Final[str] = "1"
FORMATS: Final[tuple[str, ...]] = (
    "INV-{n:06d}",
    "{yy}{n:05d}",
    "F{n:07d}",
    "{n}",
    "RE{yy}-{n:04d}",
)
START_LOW: Final[int] = 1000
START_SPAN: Final[int] = 90_000
CHUNK: Final[int] = 50_000
COLUMNS: Final[tuple[str, ...]] = ("supplier_invoice_no",)
INVOICE_SQL: Final[str] = """
SELECT i.*
FROM ont.invoice AS i
WHERE i._src_system = 'bpi'
ORDER BY i.supplier_id, i.posted_at, i.id
"""


class InvoiceRef(NamedTuple):
    """The fields of one invoice that the numbering reads."""

    id: str
    posted_at: datetime
    po_item_id: str
    status: str


def start_number(seed: str, supplier_key: str) -> int:
    """The first number of a supplier, between 1000 and 90999."""
    return START_LOW + int(draw(seed, NAME, VERSION, supplier_key, slot=1) * START_SPAN)


def render(fmt: str, number: int, posted_at: datetime) -> str:
    """The supplier invoice number text: the format with the number and the two-digit UTC year."""
    year = f"{posted_at.astimezone(UTC).year % 100:02d}"
    return fmt.format(n=number, yy=year)


def assign_numbers(
    supplier_key: str,
    invoices: Sequence[InvoiceRef],
    seed: str,
) -> tuple[str, dict[str, int]]:
    """The supplier's format and the number of each invoice (ordered by posted_at, id)."""
    fmt = pick(seed, NAME, VERSION, supplier_key, FORMATS)
    counter = start_number(seed, supplier_key)
    numbers: dict[str, int] = {}
    previous: dict[str, InvoiceRef] = {}
    for invoice in sorted(invoices, key=lambda ref: (ref.posted_at, ref.id)):
        before = previous.get(invoice.po_item_id)
        previous[invoice.po_item_id] = invoice
        if before is not None and before.status == "CANCELLED":
            numbers[invoice.id] = numbers[before.id]
        else:
            numbers[invoice.id] = counter
            counter += 1 + int(draw(seed, NAME, VERSION, invoice.id) * 3)
    return fmt, numbers


def number_sequence(
    supplier_key: str,
    invoices: Sequence[InvoiceRef],
    seed: str,
) -> dict[str, str]:
    """The supplier invoice number text of each invoice, keyed by invoice id."""
    fmt, numbers = assign_numbers(supplier_key, invoices, seed)
    return {ref.id: render(fmt, numbers[ref.id], ref.posted_at) for ref in invoices}


def _plus(total: TableCounts, more: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=total.inserted + more.inserted,
        updated=total.updated + more.updated,
        unchanged=total.unchanged + more.unchanged,
    )


def _hashed(row: Mapping[str, object], values: Mapping[str, object]) -> dict[str, object]:
    full = {**row, **values}
    return {**values, "_ont_hash": hash_row(TYPE_NAME["invoice"], full)}


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write invoice.supplier_invoice_no for every BPI invoice, in one transaction."""
    params: dict[str, object] = {
        "formats": list(FORMATS),
        "start_low": START_LOW,
        "start_span": START_SPAN,
        "max_step": 3,
    }
    out = OutputHash()
    out.add("_params", params)
    total = TableCounts(inserted=0, updated=0, unchanged=0)
    rows_out = 0
    with conn.transaction():
        cur = conn.cursor()
        pending: list[tuple[str, Mapping[str, object]]] = []
        rows = stream(lambda: conn.cursor(name="syn_invoice_no"), INVOICE_SQL, {})
        for supplier_id, group in groupby(rows, key=lambda row: str(row["supplier_id"])):
            members = list(group)
            refs = [
                InvoiceRef(
                    id=str(member["id"]),
                    posted_at=cast(datetime, member["posted_at"]),
                    po_item_id=str(member["po_item_id"]),
                    status=str(member["status"]),
                )
                for member in members
            ]
            numbers = number_sequence(supplier_id, refs, seed)
            for member in members:
                invoice_id = str(member["id"])
                values: dict[str, object] = {"supplier_invoice_no": numbers[invoice_id]}
                out.add(invoice_id, values)
                pending.append((invoice_id, _hashed(member, values)))
                rows_out += 1
            if len(pending) >= CHUNK:
                total = _plus(
                    total,
                    apply_updates(
                        cur,
                        table="ont.invoice",
                        columns=COLUMNS,
                        rows=pending,
                        load_id=load_id,
                        loaded_at=loaded_at,
                    ),
                )
                pending.clear()
        total = _plus(
            total,
            apply_updates(
                cur,
                table="ont.invoice",
                columns=COLUMNS,
                rows=pending,
                load_id=load_id,
                loaded_at=loaded_at,
            ),
        )
    return GenResult(
        name=NAME,
        version=VERSION,
        counts={"ont.invoice": total},
        rows_out=rows_out,
        output_sha256=out.hexdigest(),
        params=params,
    )
