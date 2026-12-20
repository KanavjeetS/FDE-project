"""The ont.invoice hold write that follows a hold or a release (ADR-25).

ont is the system of record (ADR-6), and only the action service changes invoice holds. So when a
hold_invoice or release_invoice action reaches EXECUTED, the worker writes ont.invoice in the same
transaction as the action state and its audit record (worker._settle). An undo is a new action of
the other kind, so it goes through here too.

The write matches ERPNext (erpnext-writeback skill): block_invoice(hold_comment) sets on_hold and
the hold comment, so a hold sets on_hold = true and hold_comment = the action's reason (precheck
NO_REASON refuses a hold without one); unblock_invoice() clears on_hold only and leaves the comment,
so a release sets on_hold = false and leaves hold_comment as it is. ct_actions holds UPDATE on those
two columns of ont.invoice and nothing wider (migration 0017).

The write is scoped to the action's organisation, by erp_name (unique in ont.invoice). A row that
does not match is recorded in the audit payload and does not fail the action. A write the table's
integrity rules refuse (a check, not-null or foreign-key violation: SQLSTATE class 23) runs in a
savepoint, so the action and its audit still commit and the refusal is recorded with its SQLSTATE
and constraint name. Any other database error (a lock timeout, a deadlock, a serialization failure,
a missing privilege, a lost connection) is raised: the settle transaction rolls back, the outbox row
stays pending under its lease, and the worker settles it again on the next claim. An error that
never clears (a revoked grant, a constraint outside class 23) would retry forever, so on the last
claim (MAX_ATTEMPTS) the worker settles the action without this write and records `mirror_error` in
the audit payload instead; reconcile_holds brings that invoice into step later.
"""

from __future__ import annotations

from typing import Any, Final

import psycopg

from ct_actions.authority import ActionType
from ct_actions.db import Connection
from ct_actions.ports import ActionContext

# The value on_hold takes after the action: a hold sets it, a release clears it.
HELD_AFTER: Final[dict[ActionType, bool]] = {
    ActionType.HOLD_INVOICE: True,
    ActionType.RELEASE_INVOICE: False,
}

# Both are scoped to the action's organisation and the invoice's ERPNext name.
_HOLD: Final = (
    "UPDATE ont.invoice SET on_hold = true, hold_comment = %s"
    " WHERE erp_name = %s"
    " AND org_id = (SELECT org_id FROM ont.action WHERE id = %s)"
    " RETURNING id"
)
_RELEASE: Final = (
    "UPDATE ont.invoice SET on_hold = false"
    " WHERE erp_name = %s"
    " AND org_id = (SELECT org_id FROM ont.action WHERE id = %s)"
    " RETURNING id"
)


def _comment(reason: str | None) -> str | None:
    """The hold comment: the action's reason, stripped. None if blank (the hold check refuses)."""
    if reason is None:
        return None
    stripped = reason.strip()
    return stripped or None


def mirror_hold(conn: Connection, ctx: ActionContext) -> dict[str, Any] | None:
    """Write ont.invoice for an executed hold or release. None for any other action type.

    Must run inside the caller's transaction. The statement runs in a savepoint, so an integrity
    refusal does not abort that transaction; every other database error is raised.
    """
    held = HELD_AFTER.get(ctx.action_type)
    if held is None:
        return None
    params: tuple[str | None, ...]
    if held:
        sql, params = _HOLD, (_comment(ctx.reason), ctx.target, ctx.action_id)
    else:
        sql, params = _RELEASE, (ctx.target, ctx.action_id)
    try:
        with conn.transaction():
            rows = conn.execute(sql, params).fetchall()
    except psycopg.errors.IntegrityError as exc:
        return {
            "status": "refused",
            "on_hold": held,
            "sqlstate": exc.sqlstate,
            "constraint": getattr(exc.diag, "constraint_name", None),
        }
    if not rows:
        return {"status": "no_match", "on_hold": held}
    return {"status": "updated", "on_hold": held}


def mirror_error(ctx: ActionContext, exc: psycopg.Error) -> dict[str, Any] | None:
    """The audit record of a mirror write the worker gave up on: the SQLSTATE and the class name,
    never the message text. None for an action type that has no mirror."""
    held = HELD_AFTER.get(ctx.action_type)
    if held is None:
        return None
    return {
        "status": "error",
        "on_hold": held,
        "sqlstate": exc.sqlstate,
        "error": type(exc).__name__,
    }
