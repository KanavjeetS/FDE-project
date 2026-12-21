"""Backfill ont.invoice.on_hold from the action history (ADR-25).

The hold mirror (hold_mirror.py) only writes from the day it runs. This command brings the
invoices that were held or released before it into step. For each invoice that an EXECUTED
hold_invoice or release_invoice action touched, the latest such action decides on_hold: a hold sets
it, a release clears it. "Latest" is by the time the action's settlement was audited. Nothing is
guessed: an invoice with no action history is left as it is, and so is one already in step.

The action history can be stale. Gate 5 releases its holds in ERPNext directly (the test teardown),
outside the action path, so a hold that was EXECUTED can be released in ERPNext with no release
action behind it. ERPNext is therefore asked about every invoice the plan would change, and an
invoice whose ERPNext on_hold disagrees with the latest action is left as it is: the history, not
ERPNext, is what is stale. An invoice ERPNext does not answer for is left as it is too.

Dry run by default. --apply writes, in one transaction. Only counts are printed, never an id, a
comment or a secret.

The write runs as the owner login (connect_owner, as the authority seed does): it is an operator
backfill, not the action path, so it does not use the ct_actions grant of 0017 (which only
worker._settle uses). A hold must carry its comment (the invoice_hold_has_comment_check
constraint): a hold that has no comment yet gets the reason its action recorded, which is the
comment ERPNext holds carry, and a comment the invoice already has is kept.

Usage (from the repo root, with .env loaded):
  uv run python -m ct_actions.reconcile_holds            dry run: prints the counts
  uv run python -m ct_actions.reconcile_holds --apply    writes ont.invoice.on_hold

ERPNext is reached at ERPNEXT_URL, or, when ERPNEXT_EXEC_CONTAINER and ERPNEXT_EXEC_SITE are set,
inside that backend container with that site as Host (exec_transport.py): on the dev stack the
frontend proxy serves only the default site, so a learner site is reached this way.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol, cast

from ct_actions.config import Settings
from ct_actions.db import Connection, connect_owner
from ct_actions.erp import ErpClient
from ct_actions.exec_transport import exec_transport_from_env
from ct_actions.ports import ErpDoc, ErpError

# The ERPNext doctype of an invoice, and the ERPNext field that holds it.
ERP_DOCTYPE: Final = "Purchase Invoice"

# The ERPNext on_hold of one invoice: True or False, or None when ERPNext does not answer for it.
ErpOnHold = Callable[[str], bool | None]

# The latest EXECUTED hold or release per (org, ERPNext name). A hold's undo is a release of its own
# (EXECUTED), so the latest one is the state an undo leaves. UNDONE originals are not EXECUTED.
LATEST_SQL: Final = """
WITH executed AS (
  SELECT a.id, a.org_id, a.target_key, a.action_type, a.reason,
         (SELECT max(r.created_at) FROM ont.audit_record r WHERE r.action_key = a.id)
           AS executed_at
  FROM ont.action a
  WHERE a.state = 'EXECUTED' AND a.action_type IN ('hold_invoice', 'release_invoice')
)
SELECT DISTINCT ON (org_id, target_key)
       org_id, target_key, action_type, id, reason
FROM executed
ORDER BY org_id, target_key, executed_at DESC NULLS LAST, id DESC
"""

COUNT_SQL: Final = "SELECT count(*) FILTER (WHERE on_hold), count(*) FROM ont.invoice"
INVOICE_SQL: Final = (
    "SELECT id, on_hold, hold_comment FROM ont.invoice WHERE erp_name = %s AND org_id = %s"
)
# hold_comment is kept when a comment already exists, so a hold never loses the comment it has.
SET_HOLD_SQL: Final = (
    "UPDATE ont.invoice SET on_hold = true, hold_comment = COALESCE(hold_comment, %s) WHERE id = %s"
)
CLEAR_HOLD_SQL: Final = "UPDATE ont.invoice SET on_hold = false WHERE id = %s"
# Invoices in ont that are held and have no executed hold or release behind them (reported only).
UNEXPLAINED_SQL: Final = (
    "SELECT count(*) FROM ont.invoice i WHERE i.on_hold AND NOT EXISTS ("
    " SELECT 1 FROM ont.action a WHERE a.target_key = i.erp_name AND a.org_id = i.org_id"
    " AND a.state = 'EXECUTED' AND a.action_type IN ('hold_invoice', 'release_invoice'))"
)


@dataclass(frozen=True)
class Latest:
    org_id: str
    erp_name: str
    holds: bool  # True when the latest executed action is a hold
    reason: str | None


@dataclass
class Counts:
    actions_considered: int = 0
    invoices_with_history: int = 0
    would_change: int = 0  # set by the plan, whether or not it is applied
    changed: int = 0
    already_in_step: int = 0
    excluded: int = 0  # named with --exclude: left as they are, by the operator's choice
    no_invoice: int = 0
    hold_without_comment: int = 0  # a hold whose action carries no reason: left unchanged
    held_without_history: int = 0  # held in ont, no action behind it: reported, never changed
    erp_disagrees: int = 0  # ERPNext's on_hold is not the latest action's: left unchanged
    erp_unknown: int = 0  # ERPNext does not answer for the invoice: left unchanged


class _GetDoc(Protocol):
    def get_doc(self, doctype: str, name: str) -> ErpDoc: ...


def latest_of(rows: Sequence[tuple[object, ...]]) -> list[Latest]:
    """The latest hold or release per invoice, from LATEST_SQL rows (org, name, type, id, why)."""
    return [
        Latest(
            org_id=str(org),
            erp_name=str(name),
            holds=str(action_type) == "hold_invoice",
            reason=None if reason is None else str(reason),
        )
        for org, name, action_type, _action_id, reason in rows
    ]


def erp_on_hold_lookup(erp: _GetDoc) -> ErpOnHold:
    """The ERPNext on_hold of a Purchase Invoice by name (a read only). None when ERPNext errors."""

    def lookup(erp_name: str) -> bool | None:
        try:
            doc = erp.get_doc(ERP_DOCTYPE, erp_name)
        except ErpError:
            return None
        value = doc.data.get("on_hold")
        return value is not None and value != "" and int(str(value)) == 1

    return lookup


def reconcile(
    conn: Connection,
    *,
    apply: bool,
    erp_on_hold: ErpOnHold,
    exclude: frozenset[str] = frozenset(),
) -> Counts:
    """Plan (and, with apply, write) the on_hold of every invoice with action history.

    An invoice is changed only when ERPNext answers and its on_hold is the latest action's state.
    `exclude` names ERPNext invoices the operator keeps as they are, by choice; it is printed.
    """
    counts = Counts()
    latest = latest_of(conn.execute(LATEST_SQL).fetchall())
    counts.actions_considered = len(latest)
    counts.invoices_with_history = len({(item.org_id, item.erp_name) for item in latest})
    for item in latest:
        if item.erp_name in exclude:
            counts.excluded += 1
            continue
        row = conn.execute(INVOICE_SQL, (item.erp_name, item.org_id)).fetchone()
        if row is None:
            counts.no_invoice += 1
            continue
        invoice_id, on_hold, hold_comment = str(row[0]), bool(row[1]), row[2]
        if on_hold == item.holds:
            counts.already_in_step += 1
            continue
        if item.holds and hold_comment is None and not (item.reason or "").strip():
            counts.hold_without_comment += 1
            continue
        erp_held = erp_on_hold(item.erp_name)
        if erp_held is None:
            counts.erp_unknown += 1
            continue
        if erp_held != item.holds:
            counts.erp_disagrees += 1
            continue
        counts.would_change += 1
        if not apply:
            continue
        if item.holds:
            conn.execute(SET_HOLD_SQL, (item.reason, invoice_id))
        else:
            conn.execute(CLEAR_HOLD_SQL, (invoice_id,))
        counts.changed += 1
    counts.held_without_history = _scalar(conn, UNEXPLAINED_SQL)
    return counts


def _scalar(conn: Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    if row is None:
        raise RuntimeError("the count query returned no row")
    return int(cast(int, row[0]))


def _held_and_total(conn: Connection) -> tuple[int, int]:
    row = conn.execute(COUNT_SQL).fetchone()
    if row is None:
        raise RuntimeError("the count query returned no row")
    return int(cast(int, row[0])), int(cast(int, row[1]))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ct_actions.reconcile_holds")
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="ERP_NAME",
        help="leave this ERPNext invoice as it is (repeatable)",
    )
    args = parser.parse_args(argv)
    exclude = frozenset(args.exclude)

    settings = Settings.from_env()
    conn = connect_owner(settings)
    try:
        with ErpClient(
            settings.erp_url,
            settings.erp_key,
            settings.erp_secret,
            transport=exec_transport_from_env(),
        ) as erp:
            held_before, total = _held_and_total(conn)
            conn.rollback()
            counts = reconcile(
                conn,
                apply=args.apply,
                erp_on_hold=erp_on_hold_lookup(erp),
                exclude=exclude,
            )
            if args.apply:
                conn.commit()
            else:
                conn.rollback()
            held_after, _ = _held_and_total(conn)
            conn.rollback()
    finally:
        conn.close()

    mode = "applied" if args.apply else "dry run (nothing written)"
    print(f"reconcile holds: {mode}")
    print(f"ont.invoice rows: {total}; on_hold before: {held_before}; on_hold after: {held_after}")
    print(f"latest EXECUTED hold or release per invoice: {counts.actions_considered}")
    print(f"invoices with action history: {counts.invoices_with_history}")
    print(f"to change: {counts.would_change}; changed: {counts.changed}")
    print(f"already in step: {counts.already_in_step}")
    print(f"excluded by --exclude: {counts.excluded}")
    print(f"no matching ont.invoice row: {counts.no_invoice}")
    print(f"ERPNext disagrees with the latest action, left unchanged: {counts.erp_disagrees}")
    print(f"ERPNext does not answer for the invoice, left unchanged: {counts.erp_unknown}")
    print(f"hold with no comment, left unchanged: {counts.hold_without_comment}")
    print(f"held in ont, no hold or release in the action history: {counts.held_without_history}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
