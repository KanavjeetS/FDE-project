"""The outbox of ERPNext calls (PHASE_5_PLAN A7, A8): one row per call, claimed under a lease.

A claim moves `next_at` forward by the lease and counts the attempt in the same transaction, so a
worker that dies mid-call leaves a row that is due again later with `attempts` above zero. The
worker then looks the action up before it writes again. A row in state `sent` or `done` is never
claimed again, which is what makes an email go out once.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Final, cast

import psycopg
from psycopg.types.json import Jsonb

from ct_actions.audit_writer import plain

Connection = psycopg.Connection[tuple[object, ...]]
FINAL_STATES: Final = frozenset({"sent", "done", "failed"})


@dataclass(frozen=True)
class OutboxRow:
    id: int
    action_id: str
    step: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    attempts: int = 0  # attempts made before this claim: above zero means a retry


def enqueue(
    conn: Connection,
    action_id: str,
    step: str,
    payload: Mapping[str, Any],
    *,
    now: datetime,
) -> int:
    """Queue one ERPNext call as `pending`, due at `now`. Returns the outbox id."""
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO ops.outbox (action_id, step, payload, state, attempts, next_at)"
            " VALUES (%s, %s, %s, 'pending', 0, %s) RETURNING id",
            (action_id, step, Jsonb(plain(payload)), now),
        ).fetchone()
    if row is None:
        raise RuntimeError("the outbox insert returned no id")
    return int(cast(tuple[Any, ...], row)[0])


def claim_next(
    conn: Connection,
    *,
    now: datetime,
    lease_s: int,
    action_id: str | None = None,
) -> OutboxRow | None:
    """Lease the oldest pending row that is due (of `action_id` when given), or return None.

    Rows locked by another worker are skipped, never waited for. The attempt is counted and the
    lease set in the same transaction as the claim.
    """
    with conn.transaction():
        cursor = conn.execute(
            "SELECT id, action_id, step, payload, attempts FROM ops.outbox"
            " WHERE state = 'pending' AND next_at <= %s"
            " AND (%s::text IS NULL OR action_id = %s)"
            " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
            (now, action_id, action_id),
        )
        found = cursor.fetchone()
        if found is None:
            return None
        row = cast(tuple[Any, ...], found)
        conn.execute(
            "UPDATE ops.outbox SET attempts = attempts + 1, next_at = %s WHERE id = %s",
            (now + timedelta(seconds=lease_s), row[0]),
        )
    return OutboxRow(
        id=int(row[0]),
        action_id=str(row[1]),
        step=str(row[2]),
        payload=dict(row[3]),
        attempts=int(row[4]),
    )


def reschedule(conn: Connection, row_id: int, *, next_at: datetime) -> None:
    """Make a pending row due again at `next_at` (an unreadable ERPNext before any write)."""
    with conn.transaction():
        conn.execute(
            "UPDATE ops.outbox SET next_at = %s WHERE id = %s AND state = 'pending'",
            (next_at, row_id),
        )


def finish(conn: Connection, row_id: int, state: str, response_code: int | None) -> None:
    """Move a pending row to a final state, with the ERPNext response code. Only pending rows move:
    a row already `sent` or `done` is never written again."""
    if state not in FINAL_STATES:
        raise ValueError("outbox state must be one of sent, done, failed")
    with conn.transaction():
        done = conn.execute(
            "UPDATE ops.outbox SET state = %s, response_code = %s"
            " WHERE id = %s AND state = 'pending'",
            (state, response_code, row_id),
        )
        if done.rowcount != 1:
            raise LookupError(f"outbox row {row_id} is not pending")
