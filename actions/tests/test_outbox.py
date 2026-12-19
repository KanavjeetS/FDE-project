"""The outbox (PHASE_5_PLAN A7, A8): one row per ERPNext call, claimed under a lease.

Live against the scratch database (skipped without CT_ACTIONS_SCRATCH=1). The lease is the
crash-safety rule: a claimed row cannot be claimed again until its lease runs out, and a row in
state `sent` or `done` is never claimed again (exactly-once email).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions.config import Settings
from ct_actions.db import connect_actions
from ct_actions.outbox import claim_next, enqueue, finish, reschedule

LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
Conn = psycopg.Connection[tuple[object, ...]]
# Far in the past, so rows that other live tests queued (stamped with the real clock) are never due.
T0 = datetime(2000, 1, 1, 10, 0, 0, tzinfo=UTC)


@pytest.fixture
def conn(live_settings: Settings) -> Iterator[Conn]:
    connection = connect_actions(replace(live_settings))
    try:
        yield connection
    finally:
        connection.close()


def insert_action(conn: Conn, action_id: str) -> None:
    conn.execute(
        "INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,"
        " org_id, action_type, state, requester_id, approver_id, ai_assisted, target_key)"
        " VALUES (%s, 'ct', %s, 'ct-actions', now(), repeat('a', 64), %s, 'hold_invoice',"
        " 'ACCEPTED', 'ana.clerk', NULL, false, 'PINV-OUTBOX')",
        (action_id, action_id, ORG_ID),
    )
    conn.commit()


@LIVE
def test_a_claimed_row_is_leased_and_not_claimable_twice(conn: Conn) -> None:
    insert_action(conn, "act.ct.outbox-lease")
    with conn.transaction():
        row_id = enqueue(conn, "act.ct.outbox-lease", "hold_invoice", {"n": 1}, now=T0)
    with conn.transaction():
        first = claim_next(conn, now=T0, lease_s=300)
    assert first is not None
    assert first.id == row_id
    assert first.attempts == 0
    assert first.payload == {"n": 1}
    with conn.transaction():
        again = claim_next(conn, now=T0 + timedelta(seconds=10), lease_s=300)
    assert again is None or again.id != row_id


@LIVE
def test_an_expired_lease_is_claimed_again_with_the_earlier_attempt_count(conn: Conn) -> None:
    insert_action(conn, "act.ct.outbox-expired")
    with conn.transaction():
        row_id = enqueue(conn, "act.ct.outbox-expired", "hold_invoice", {}, now=T0)
    with conn.transaction():
        claim_next(conn, now=T0, lease_s=60)
    with conn.transaction():
        later = claim_next(conn, now=T0 + timedelta(seconds=61), lease_s=60)
    assert later is not None
    assert later.id == row_id
    assert later.attempts == 1  # the first claim counted; this is a retry, so the worker looks up


@LIVE
def test_a_sent_row_is_never_claimed_again(conn: Conn) -> None:
    insert_action(conn, "act.ct.outbox-sent")
    with conn.transaction():
        row_id = enqueue(conn, "act.ct.outbox-sent", "send_email", {}, now=T0)
    with conn.transaction():
        claim_next(conn, now=T0, lease_s=1)
    with conn.transaction():
        finish(conn, row_id, "sent", 200)
    with conn.transaction():
        later = claim_next(conn, now=T0 + timedelta(days=1), lease_s=1)
    assert later is None or later.id != row_id


@LIVE
def test_finish_refuses_a_state_outside_the_four_and_reschedule_moves_next_at(conn: Conn) -> None:
    insert_action(conn, "act.ct.outbox-state")
    with conn.transaction():
        row_id = enqueue(conn, "act.ct.outbox-state", "hold_invoice", {}, now=T0)
    with pytest.raises(ValueError, match="state"), conn.transaction():
        finish(conn, row_id, "pending-forever", None)
    with conn.transaction():
        reschedule(conn, row_id, next_at=T0 + timedelta(hours=1))
    with conn.transaction():
        early = claim_next(conn, now=T0 + timedelta(minutes=5), lease_s=1)
    assert early is None or early.id != row_id
