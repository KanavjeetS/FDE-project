"""The service against the scratch database (PHASE_5_PLAN A2, A4, A6, A7; gate G5.1, G5.6, G5.7).

Skipped without CT_ACTIONS_SCRATCH=1. Each test uses its own target and action ids; the database
is built once per module (conftest.py). The ERPNext side is FakeErp and FakeSpec.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import psycopg
import pytest
from doubles import FakeErp, FakeSpec
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions.audit_writer import verify_chain
from ct_actions.authority import ActionType
from ct_actions.config import Settings
from ct_actions.db import connect_actions
from ct_actions.ports import ErpTimeout, PreCheck
from ct_actions.service import ActionStateError, request, undo
from ct_actions.states import State
from ct_actions.worker import run_once

LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
Conn = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def conn(live_settings: Settings) -> Iterator[Conn]:
    connection = connect_actions(replace(live_settings))
    try:
        yield connection
    finally:
        connection.close()


def registry(hold: FakeSpec | None = None, release: FakeSpec | None = None) -> dict[str, FakeSpec]:
    return {
        ActionType.HOLD_INVOICE.value: hold or FakeSpec(ActionType.HOLD_INVOICE),
        ActionType.RELEASE_INVOICE.value: release
        or FakeSpec(ActionType.RELEASE_INVOICE, undo_type=ActionType.HOLD_INVOICE),
        ActionType.APPROVE_PO.value: FakeSpec(ActionType.APPROVE_PO),
    }


def state_of(conn: Conn, action_id: str) -> str:
    row = conn.execute("SELECT state FROM ont.action WHERE id = %s", (action_id,)).fetchone()
    assert row is not None
    conn.commit()
    return str(row[0])


def count(conn: Conn, sql: str, params: tuple[object, ...]) -> int:
    row = conn.execute(sql, params).fetchone()
    conn.commit()
    assert row is not None
    return int(row[0])  # type: ignore[call-overload]


@LIVE
def test_an_accepted_request_queues_exactly_one_outbox_row(conn: Conn) -> None:
    outcome = request(
        conn,
        FakeErp(),
        registry(),
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-ACCEPT",
        {"hold_comment": "duplicate check"},
        "duplicate check",
        None,
        org_id=ORG_ID,
    )
    assert outcome.state is State.ACCEPTED
    assert state_of(conn, outcome.action_id) == "ACCEPTED"
    queued = count(
        conn,
        "SELECT count(*) FROM ops.outbox WHERE action_id = %s AND state = 'pending'",
        (outcome.action_id,),
    )
    assert queued == 1


@LIVE
def test_a_role_refusal_writes_one_audit_row_and_no_outbox_row(conn: Conn) -> None:
    outcome = request(
        conn,
        FakeErp(),
        registry(),
        ActionType.APPROVE_PO.value,
        "ben.buyer",
        "ana.clerk",
        "PO-LIVE-REFUSE",
        {},
        "try approve",
        None,
        org_id=ORG_ID,
    )
    assert outcome.state is State.REFUSED
    assert outcome.reason == "role_missing"
    assert outcome.audit_id is not None
    assert state_of(conn, outcome.action_id) == "REFUSED"
    audit = count(
        conn,
        "SELECT count(*) FROM ont.audit_record WHERE action_key = %s",
        (outcome.action_id,),
    )
    queued = count(
        conn, "SELECT count(*) FROM ops.outbox WHERE action_id = %s", (outcome.action_id,)
    )
    assert audit == 1
    assert queued == 0


@LIVE
def test_a_failed_pre_check_refuses_with_its_fixed_code(conn: Conn) -> None:
    spec = FakeSpec(
        ActionType.HOLD_INVOICE, precheck_result=PreCheck(ok=False, reason_code="ALREADY_HELD")
    )
    outcome = request(
        conn,
        FakeErp(),
        registry(hold=spec),
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-HELD",
        {},
        "dup",
        None,
        org_id=ORG_ID,
    )
    assert outcome.state is State.REFUSED
    assert outcome.reason == "ALREADY_HELD"


@LIVE
def test_undo_is_refused_before_the_action_has_executed(conn: Conn) -> None:
    outcome = request(
        conn,
        FakeErp(),
        registry(),
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-EARLY-UNDO",
        {},
        "dup",
        None,
        org_id=ORG_ID,
    )
    with pytest.raises(ActionStateError):
        undo(conn, FakeErp(), registry(), outcome.action_id, "mia.manager")
    conn.rollback()


@LIVE
def test_an_undo_the_catalogue_cannot_make_is_refused_with_no_undo_and_audited(conn: Conn) -> None:
    hold = FakeSpec(ActionType.HOLD_INVOICE, undo_error=ValueError("no_undo"))
    reg = registry(hold=hold)
    erp = FakeErp()
    original = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-NO-UNDO",
        {},
        "dup",
        None,
        org_id=ORG_ID,
    )
    run_once(conn, erp, reg, sleep=lambda _s: None, action_id=original.action_id)
    refused = undo(conn, erp, reg, original.action_id, "mia.manager")
    assert refused.state is State.REFUSED
    assert refused.reason == "NO_UNDO"
    assert refused.audit_id is not None
    assert state_of(conn, original.action_id) == "EXECUTED"


@LIVE
def test_a_lost_response_is_confirmed_by_lookup_and_written_once(conn: Conn) -> None:
    hold = FakeSpec(ActionType.HOLD_INVOICE, executions=[ErpTimeout("ERP_TIMEOUT")], lookups=[True])
    reg = registry(hold=hold)
    outcome = request(
        conn,
        FakeErp(),
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-TIMEOUT",
        {},
        "dup",
        None,
        org_id=ORG_ID,
    )
    assert run_once(conn, FakeErp(), reg, sleep=lambda _s: None, action_id=outcome.action_id) == 1
    assert state_of(conn, outcome.action_id) == "EXECUTED"
    assert hold.calls.count("execute") == 1


@LIVE
def test_a_stale_document_fails_and_nothing_is_written(conn: Conn) -> None:
    hold = FakeSpec(ActionType.HOLD_INVOICE)
    reg = registry(hold=hold)
    outcome = request(
        conn,
        FakeErp(),
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-STALE",
        {},
        "dup",
        None,
        org_id=ORG_ID,
    )
    hold.precheck_result = PreCheck(ok=True, reason_code="OK", modified="changed-after-lock")
    erp = FakeErp()
    run_once(conn, erp, reg, sleep=lambda _s: None, action_id=outcome.action_id)
    assert state_of(conn, outcome.action_id) == "FAILED"
    assert erp.writes == []
    assert "execute" not in hold.calls


@LIVE
def test_hold_then_undo_is_its_own_action_with_its_own_audit_row(conn: Conn) -> None:
    reg = registry()
    erp = FakeErp()
    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-LIVE-ROUNDTRIP",
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    run_once(conn, erp, reg, sleep=lambda _s: None, action_id=hold.action_id)
    assert state_of(conn, hold.action_id) == "EXECUTED"

    release = undo(conn, erp, reg, hold.action_id, "mia.manager")
    assert release.state is State.ACCEPTED
    run_once(conn, erp, reg, sleep=lambda _s: None, action_id=release.action_id)
    assert state_of(conn, release.action_id) == "EXECUTED"
    assert state_of(conn, hold.action_id) == "UNDONE"
    of_id = count(
        conn,
        "SELECT count(*) FROM ont.action WHERE id = %s AND of_action_id = %s",
        (release.action_id, hold.action_id),
    )
    assert of_id == 1

    with pytest.raises(ActionStateError):
        undo(conn, erp, reg, hold.action_id, "mia.manager")
    conn.rollback()
    assert verify_chain(conn).ok


@LIVE
def test_the_stored_hash_describes_the_row_after_every_state_change(conn: Conn) -> None:
    # C5: the _ont_hash of an action is recomputed when its state moves
    # (REQUESTED -> ACCEPTED here).
    from ct_actions.service import ACTION_FIELDS, action_hash

    outcome = request(
        conn,
        FakeErp(),
        registry(),
        "hold_invoice",
        "ana.clerk",
        None,
        "PINV-HASH-C5",
        {"reason": "hash check"},
        "hash check",
        None,
        org_id=ORG_ID,
    )
    assert outcome.state is State.ACCEPTED
    row = conn.execute(
        f"SELECT {', '.join(ACTION_FIELDS)}, _ont_hash FROM ont.action WHERE id = %s",  # noqa: S608
        (outcome.action_id,),
    ).fetchone()
    conn.commit()
    assert row is not None
    fields = dict(zip(ACTION_FIELDS, row[:-1], strict=True))
    assert fields["state"] == State.ACCEPTED.value
    assert row[-1] == action_hash(fields)
