"""Synthetic generator B4: payment terms of BPI suppliers and due dates of BPI invoices (task 3.9).

Spec §2.4. Terms are drawn per supplier with fixed weights (NET30 50%, NET45 20%, NET60 15%,
NET14 10%, NET90 5%). An invoice is due TERMS_DAYS after its posting date (UTC date), using the
payment terms that were just written for its supplier, in the same transaction.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import batched
from typing import Final, cast

import psycopg

from ct_loader.build_ont.types import TYPE_NAME
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    stream,
    weighted,
)
from ct_loader.upsert import hash_row

NAME: Final[str] = "terms"
VERSION: Final[str] = "1"
WEIGHTS: Final[tuple[tuple[str, Decimal], ...]] = (
    ("NET30", Decimal("0.50")),
    ("NET45", Decimal("0.20")),
    ("NET60", Decimal("0.15")),
    ("NET14", Decimal("0.10")),
    ("NET90", Decimal("0.05")),
)
TERMS_DAYS: Final[Mapping[str, int]] = {
    "NET14": 14,
    "NET30": 30,
    "NET45": 45,
    "NET60": 60,
    "NET90": 90,
}
CHUNK: Final[int] = 50_000
SUPPLIER_SQL: Final[str] = """
SELECT s.*
FROM ont.supplier AS s
WHERE s._src_system = 'bpi'
ORDER BY s.id
"""
INVOICE_SQL: Final[str] = """
SELECT i.*, s.payment_terms AS syn_terms
FROM ont.invoice AS i
JOIN ont.supplier AS s ON s.id = i.supplier_id
WHERE i._src_system = 'bpi'
ORDER BY i.id
"""


def terms_for(seed: str, supplier_key: str) -> str:
    """The payment terms of one supplier: a weighted draw keyed by the supplier."""
    return weighted(seed, NAME, VERSION, supplier_key, WEIGHTS)


def due_date(posted_at: datetime, terms: str) -> date:
    """The UTC date of the posting plus the days of the terms."""
    return posted_at.astimezone(UTC).date() + timedelta(days=TERMS_DAYS[terms])


def _plus(total: TableCounts, more: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=total.inserted + more.inserted,
        updated=total.updated + more.updated,
        unchanged=total.unchanged + more.unchanged,
    )


def _hashed(
    table: str, row: Mapping[str, object], values: Mapping[str, object]
) -> dict[str, object]:
    full = {**row, **values}
    return {**values, "_ont_hash": hash_row(TYPE_NAME[table], full)}


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write supplier.payment_terms, then invoice.due_date, in one transaction."""
    params: dict[str, object] = {
        "weights": {terms: str(weight) for terms, weight in WEIGHTS},
        "terms_days": dict(TERMS_DAYS),
    }
    out = OutputHash()
    out.add("_params", params)
    rows_out = 0
    with conn.transaction():
        cur = conn.cursor()
        supplier_rows: list[tuple[str, Mapping[str, object]]] = []
        for row in stream(lambda: conn.cursor(name="syn_terms_suppliers"), SUPPLIER_SQL, {}):
            supplier_id = str(row["id"])
            values: dict[str, object] = {"payment_terms": terms_for(seed, supplier_id)}
            out.add(supplier_id, values)
            supplier_rows.append((supplier_id, _hashed("supplier", row, values)))
            rows_out += 1
        suppliers = apply_updates(
            cur,
            table="ont.supplier",
            columns=("payment_terms",),
            rows=supplier_rows,
            load_id=load_id,
            loaded_at=loaded_at,
        )

        total = TableCounts(inserted=0, updated=0, unchanged=0)
        for chunk in batched(
            stream(lambda: conn.cursor(name="syn_terms_invoices"), INVOICE_SQL, {}), CHUNK
        ):
            pending: list[tuple[str, Mapping[str, object]]] = []
            for row in chunk:
                invoice_id = str(row["id"])
                terms = row["syn_terms"]
                if not isinstance(terms, str):
                    raise SynthError("an invoice's supplier has no payment terms")
                values = {"due_date": due_date(cast(datetime, row["posted_at"]), terms)}
                out.add(invoice_id, values)
                pending.append((invoice_id, _hashed("invoice", row, values)))
                rows_out += 1
            total = _plus(
                total,
                apply_updates(
                    cur,
                    table="ont.invoice",
                    columns=("due_date",),
                    rows=pending,
                    load_id=load_id,
                    loaded_at=loaded_at,
                ),
            )
    return GenResult(
        name=NAME,
        version=VERSION,
        counts={"ont.supplier": suppliers, "ont.invoice": total},
        rows_out=rows_out,
        output_sha256=out.hexdigest(),
        params=params,
    )
