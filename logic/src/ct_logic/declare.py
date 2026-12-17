"""Declare checks D1-D7 (Phase 4, task 4.10; PHASE_4_PLAN sections 3.11, 6.1; L25).

run() replaces every row of feat.conformance_violation with the violations visible at the run's
clock. The checks are features, not exceptions: they feed the PO page and never the inbox (L25).
run() does not commit; the caller owns the transaction (run.run commits the tick).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

import psycopg
from psycopg.types.json import Jsonb

from ct_logic.paths import read_sql
from ct_logic.types import RunContext

Conn = psycopg.Connection[Any]

CHECK_IDS: Final[tuple[str, ...]] = ("D1", "D2", "D3", "D4", "D5", "D6", "D7")
# BPI activity names used by the checks. The role arrays (activities.json) cover po_create and
# pr_create; the rest are the literal names of section 3.11.
GOODS_RECEIPT: Final = "Record Goods Receipt"
CLEAR_INVOICE: Final = "Clear Invoice"
RECORD_INVOICE_RECEIPT: Final = "Record Invoice Receipt"
DELETE_PO_ITEM: Final = "Delete Purchase Order Item"

_INSERT: Final = (
    "INSERT INTO feat.conformance_violation (item_id, check_id, as_of, run_id, evidence) "
    "VALUES (%s, %s, %s, %s, %s)"
)


def params(ctx: RunContext) -> dict[str, object]:
    """The parameters of declare_checks.sql for one run."""
    activities: Mapping[str, tuple[str, ...]] = ctx.activities
    return {
        "as_of": ctx.as_of,
        "act_po_create": list(activities["po_create"]),
        "act_pr_create": list(activities["pr_create"]),
        "goods_receipt": GOODS_RECEIPT,
        "clear_invoice": CLEAR_INVOICE,
        "record_invoice": RECORD_INVOICE_RECEIPT,
        "delete_po_item": DELETE_PO_ITEM,
    }


def run(conn: Conn, ctx: RunContext) -> dict[str, int]:
    """Replace the violations at ctx.as_of. Returns the violation count per check (all seven)."""
    violations = conn.execute(read_sql("declare_checks.sql"), params(ctx)).fetchall()
    conn.execute("DELETE FROM feat.conformance_violation")
    counts = dict.fromkeys(CHECK_IDS, 0)
    for item_id, check_id, evidence in violations:
        conn.execute(_INSERT, (item_id, check_id, ctx.as_of, ctx.run_id, Jsonb(evidence)))
        counts[str(check_id)] += 1
    return counts
