"""Gate 6 target picker (PHASE_6_PLAN task 6.10): an open exception on learner1 that can be held.

`python -m tests.gate6.pick_target` writes data/work/gate6/target.json. A candidate qualifies when:

- the exception is OPEN and its recommended action is HoldInvoice with an invoice target;
- the invoice has an ERPNext link (ont.external_id, system erpnext, Purchase Invoice);
- the ERPNext invoice is submitted, not a return, has an amount outstanding, is not on hold, and its
  grand total is above zero and at most 10,000 EUR (no second approver needed).

Candidates are taken in inbox order (ops.inbox_po by group_priority DESC, po_id), so the browser can
reach the group by the page cursor recorded here. The picker only reads. If nothing qualifies it
stops with exit 2 and writes nothing: it never plants or edits data to make a candidate.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

import httpx

from .support import (
    PAGE_SIZE,
    TARGET_FILE,
    Connection,
    encode_cursor,
    erp_session,
    owner_connection,
    read_doc,
    read_settings,
    write_json,
)

MAX_ERP_CHECKS: Final[int] = 400
OVER_LIMIT: Final[Decimal] = Decimal("10000")


def _inbox_order(conn: Connection) -> list[tuple[str, str]]:
    """(po_id, group_priority as text) in the order the inbox pages them."""
    rows = conn.execute(
        "SELECT po_id, group_priority FROM ops.inbox_po ORDER BY group_priority DESC, po_id ASC"
    ).fetchall()
    conn.rollback()
    return [(str(po), str(priority)) for po, priority in rows]


def _candidates(conn: Connection) -> list[tuple[str, str, str]]:
    """(exception_id, po_id, invoice_key) of open HoldInvoice recommendations on an invoice."""
    rows = conn.execute(
        """
        SELECT e.id, d.po_id, d.recommended_target
        FROM ops.exception_detail d
        JOIN ont.exception e ON e.id = d.exception_id
        WHERE d.recommended_action = 'HoldInvoice'
          AND e.status = 'OPEN'
          AND d.recommended_target LIKE 'inv.%'
          AND d.po_id IS NOT NULL
        """
    ).fetchall()
    conn.rollback()
    return [(str(exc), str(po), str(inv)) for exc, po, inv in rows]


def _erp_links(conn: Connection) -> dict[str, str]:
    rows = conn.execute(
        """
        SELECT object_key, external_name FROM ont.external_id
        WHERE system = 'erpnext' AND external_type = 'Purchase Invoice'
        """
    ).fetchall()
    conn.rollback()
    return {str(key): str(name) for key, name in rows}


def _refusal(doc: dict[str, Any]) -> str | None:
    """Why an ERPNext invoice cannot be held for this check, or None when it can."""
    if int(doc.get("docstatus") or 0) != 1:
        return "not submitted"
    if int(doc.get("is_return") or 0) != 0:
        return "is a return"
    if Decimal(str(doc.get("outstanding_amount") or "0")) <= 0:
        return "nothing outstanding"
    if int(doc.get("on_hold") or 0) != 0:
        return "already on hold"
    total = Decimal(str(doc.get("grand_total") or "0"))
    if total <= 0 or total > OVER_LIMIT:
        return "outside 0 to 10,000 EUR"
    return None


def pick(conn: Connection, http: httpx.Client) -> dict[str, Any] | None:
    """The first qualifying candidate in inbox order, or None. Reads only."""
    order = _inbox_order(conn)
    index = {po: position for position, (po, _priority) in enumerate(order)}
    links = _erp_links(conn)
    ranked = sorted(
        (
            (index[po], exc, po, inv)
            for exc, po, inv in _candidates(conn)
            if po in index and inv in links
        ),
        key=lambda item: (item[0], item[1]),
    )
    refusals: dict[str, int] = {}
    checks = 0
    for position, exc, po, inv in ranked:
        if checks >= MAX_ERP_CHECKS:
            break
        checks += 1
        erp_name = links[inv]
        doc = read_doc(http, "Purchase Invoice", erp_name)
        reason = "not in ERPNext" if doc is None else _refusal(doc)
        if reason is not None:
            refusals[reason] = refusals.get(reason, 0) + 1
            continue
        page_index = position // PAGE_SIZE
        cursor: str | None = None
        if page_index > 0:
            prev_po, prev_priority = order[page_index * PAGE_SIZE - 1]
            cursor = encode_cursor(prev_priority, prev_po)
        assert doc is not None
        return {
            "exception_id": exc,
            "po_id": po,
            "invoice_key": inv,
            "erp_name": erp_name,
            "grand_total": str(doc.get("grand_total")),
            "inbox_index": position,
            "page_size": PAGE_SIZE,
            "page_index": page_index,
            "cursor": cursor,
            "candidates_in_inbox": len(ranked),
            "erp_checks": checks,
            "refusals": refusals,
            "picked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    print(
        f"no qualifying exception: {len(ranked)} candidates, {checks} checked, refusals {refusals}",
        file=sys.stderr,
    )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.gate6.pick_target")
    parser.parse_args(argv)
    settings = read_settings()
    TARGET_FILE.unlink(missing_ok=True)
    conn = owner_connection(settings)
    container, http = erp_session(settings)
    try:
        target = pick(conn, http)
    finally:
        http.close()
        conn.close()
    if target is None:
        print(
            "target: none found on learner1; nothing written (see the reasons above)",
            file=sys.stderr,
        )
        return 2
    write_json(TARGET_FILE, target)
    print(
        f"target: exception {target['exception_id']} on {target['po_id']}, invoice "
        f"{target['erp_name']} ({target['grand_total']} EUR), inbox index {target['inbox_index']}, "
        f"page {target['page_index']}, container {container[:12]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
