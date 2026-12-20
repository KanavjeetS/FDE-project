"""The hold mirror against the scratch database (ADR-25): a hold and its undo write ont.invoice.

Skipped without CT_ACTIONS_SCRATCH=1. The invoice rows are written by the owner login, as the loader
writes them, with the chain a real invoice has (supplier, purchase order, PO item). The action runs
through the service and the worker, as ct_actions, so the column grant of 0017 is what is tested.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from doubles import FakeErp, FakeSpec
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions.authority import ActionType
from ct_actions.config import Settings
from ct_actions.db import connect_actions, connect_owner
from ct_actions.service import request, undo
from ct_actions.worker import run_once

LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
Conn = psycopg.Connection[tuple[object, ...]]

SUPPLIER = """
INSERT INTO ont.supplier (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                          org_id, vendor_code, name, blocked_for_invoices)
VALUES ('sup.ct.mirror1', 'ct', 'sup-mirror1', 'load-test', now(), repeat('a', 64), %(org)s,
        'vendorID_MIRROR1', 'Mirror supplier', false)
ON CONFLICT (id) DO NOTHING
"""

PURCHASE_ORDER = """
INSERT INTO ont.purchase_order (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                                org_id, document_no, company, doc_type, status, grand_total_eur,
                                supplier_id)
VALUES ('po.ct.mirror1', 'ct', 'po-mirror1', 'load-test', now(), repeat('a', 64), %(org)s,
        'PO-MIRROR1', 'Test company', 'NB', 'APPROVED', 1000, 'sup.ct.mirror1')
ON CONFLICT (id) DO NOTHING
"""

PO_ITEM = """
INSERT INTO ont.po_item (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                         org_id, flow_type, net_value_eur, purchase_order_id)
VALUES ('poi.ct.mirror1', 'ct', 'poi-mirror1', 'load-test', now(), repeat('a', 64), %(org)s,
        'THREE_WAY_INV_AFTER_GR', 1000, 'po.ct.mirror1')
ON CONFLICT (id) DO NOTHING
"""

INVOICE = """
INSERT INTO ont.invoice (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,
                         org_id, erp_name, amount_eur, outstanding_eur, status, is_return,
                         on_hold, hold_comment, posted_at, po_item_id, supplier_id)
VALUES (%(id)s, 'ct', %(src)s, 'load-test', now(), repeat('a', 64), %(org)s, %(erp)s, 100, 100,
        'SUBMITTED', false, false, %(comment)s, now(), 'poi.ct.mirror1', 'sup.ct.mirror1')
"""


def _seed_invoice(settings: Settings, key: str, hold_comment: str | None) -> str:
    """One submitted, not-held invoice of the test organisation. Returns its ERPNext name."""
    erp_name = f"PINV-MIRROR-{key}"
    owner = connect_owner(settings)
    try:
        for statement in (SUPPLIER, PURCHASE_ORDER, PO_ITEM):
            owner.execute(statement, {"org": ORG_ID})
        owner.execute(
            INVOICE,
            {
                "id": f"inv.ct.mirror{key}",
                "src": f"inv-mirror{key}",
                "org": ORG_ID,
                "erp": erp_name,
                "comment": hold_comment,
            },
        )
        owner.commit()
    finally:
        owner.close()
    return erp_name


def _hold_state(settings: Settings, erp_name: str) -> tuple[bool, str | None]:
    owner = connect_owner(settings)
    try:
        row = owner.execute(
            "SELECT on_hold, hold_comment FROM ont.invoice WHERE erp_name = %s", (erp_name,)
        ).fetchone()
        owner.commit()
    finally:
        owner.close()
    assert row is not None
    return bool(row[0]), None if row[1] is None else str(row[1])


def _on_hold(settings: Settings, erp_name: str) -> bool:
    return _hold_state(settings, erp_name)[0]


def _mirror_payloads(conn: Conn, action_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT p.payload FROM ops.audit_payload p JOIN ont.audit_record r ON r.id = p.audit_id"
        " WHERE r.action_key = %s ORDER BY r.created_at, r.id",
        (action_id,),
    ).fetchall()
    conn.commit()
    return [row[0] for row in rows if isinstance(row[0], dict) and "ont_invoice_hold" in row[0]]  # type: ignore[index]


@pytest.fixture
def conn(live_settings: Settings) -> Iterator[Conn]:
    connection = connect_actions(replace(live_settings))
    try:
        yield connection
    finally:
        connection.close()


def _registry() -> dict[str, FakeSpec]:
    return {
        ActionType.HOLD_INVOICE.value: FakeSpec(ActionType.HOLD_INVOICE),
        ActionType.RELEASE_INVOICE.value: FakeSpec(
            ActionType.RELEASE_INVOICE, undo_type=ActionType.HOLD_INVOICE
        ),
    }


def _run(conn: Conn, erp: FakeErp, reg: dict[str, FakeSpec], action_id: str) -> None:
    run_once(conn, erp, reg, sleep=lambda _s: None, action_id=action_id)


@LIVE
def test_a_hold_then_its_undo_set_and_clear_on_hold_through_the_grant(
    conn: Conn, live_settings: Settings
) -> None:
    erp_name = _seed_invoice(live_settings, "1", hold_comment="earlier comment")
    assert _on_hold(live_settings, erp_name) is False
    reg = _registry()
    erp = FakeErp()

    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        erp_name,
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    _run(conn, erp, reg, hold.action_id)
    # The hold comment is the action's reason, as ERPNext block_invoice(hold_comment) sets it.
    assert _hold_state(live_settings, erp_name) == (True, "dup")
    held = _mirror_payloads(conn, hold.action_id)
    assert held and held[-1]["ont_invoice_hold"] == {"status": "updated", "on_hold": True}

    release = undo(conn, erp, reg, hold.action_id, "mia.manager")
    _run(conn, erp, reg, release.action_id)
    # unblock_invoice() leaves the comment in ERPNext; ont keeps it too.
    assert _hold_state(live_settings, erp_name) == (False, "dup")
    cleared = _mirror_payloads(conn, release.action_id)
    assert cleared and cleared[-1]["ont_invoice_hold"] == {"status": "updated", "on_hold": False}


@LIVE
def test_a_hold_on_an_invoice_with_no_comment_writes_the_reason_through_the_grant(
    conn: Conn, live_settings: Settings
) -> None:
    # ont.invoice.hold_comment is NULL here. 0017 grants UPDATE (on_hold, hold_comment), so the
    # hold check (NOT on_hold OR hold_comment IS NOT NULL) is met by the reason, never refused.
    erp_name = _seed_invoice(live_settings, "2", hold_comment=None)
    reg = _registry()
    erp = FakeErp()

    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        erp_name,
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    _run(conn, erp, reg, hold.action_id)
    assert _state(conn, hold.action_id) == "EXECUTED"
    assert _hold_state(live_settings, erp_name) == (True, "dup")
    assert _mirror_payloads(conn, hold.action_id)[-1]["ont_invoice_hold"]["status"] == "updated"


def _state(conn: Conn, action_id: str) -> str:
    row = conn.execute("SELECT state FROM ont.action WHERE id = %s", (action_id,)).fetchone()
    conn.commit()
    assert row is not None
    return str(row[0])


@LIVE
def test_a_locked_invoice_rolls_the_settle_back_and_the_next_claim_settles_it(
    conn: Conn, live_settings: Settings
) -> None:
    # Another session holds the invoice row. The mirror's UPDATE hits lock_timeout, which is not
    # an integrity refusal: the settle transaction rolls back (no EXECUTED, no audit, the outbox
    # row still pending) and run_once goes on. Once the lock is gone, the next claim after the
    # lease finds the hold done in ERPNext and settles the action, mirror included.
    erp_name = _seed_invoice(live_settings, "3", hold_comment=None)
    spec = FakeSpec(ActionType.HOLD_INVOICE)
    reg = {ActionType.HOLD_INVOICE.value: spec}
    erp = FakeErp()
    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        erp_name,
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    locker = connect_owner(live_settings)
    try:
        locker.execute("SELECT id FROM ont.invoice WHERE erp_name = %s FOR UPDATE", (erp_name,))
        conn.execute("SET lock_timeout = '300ms'")
        conn.commit()
        _run(conn, erp, reg, hold.action_id)
        assert _state(conn, hold.action_id) == "ACCEPTED"
        assert _mirror_payloads(conn, hold.action_id) == []
        pending = conn.execute(
            "SELECT state FROM ops.outbox WHERE action_id = %s", (hold.action_id,)
        ).fetchone()
        conn.commit()
        assert pending is not None and pending[0] == "pending"
    finally:
        locker.rollback()
        locker.close()
        conn.execute("RESET lock_timeout")
        conn.commit()

    spec.lookups.append(True)  # ERPNext shows the hold: the retry settles by lookup
    after_lease = datetime.now(UTC) + timedelta(seconds=live_settings.lease_s + 60)
    run_once(
        conn, erp, reg, sleep=lambda _s: None, action_id=hold.action_id, now=lambda: after_lease
    )
    assert _state(conn, hold.action_id) == "EXECUTED"
    assert _hold_state(live_settings, erp_name) == (True, "dup")
    assert _mirror_payloads(conn, hold.action_id)[-1]["ont_invoice_hold"] == {
        "status": "updated",
        "on_hold": True,
    }


@LIVE
def test_a_hold_with_no_matching_invoice_is_recorded_and_not_an_error(conn: Conn) -> None:
    reg = _registry()
    erp = FakeErp()
    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        "PINV-NOT-IN-ONT",
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    _run(conn, erp, reg, hold.action_id)
    payloads = _mirror_payloads(conn, hold.action_id)
    assert payloads[-1]["ont_invoice_hold"] == {"status": "no_match", "on_hold": True}


@LIVE
def test_a_mirror_that_never_succeeds_is_given_up_on_the_last_claim_and_recorded(
    conn: Conn, live_settings: Settings
) -> None:
    # The column grant of 0017 is taken back, so every settle of the hold rolls back. Each claim
    # after the lease finds the hold done in ERPNext; on the last one (MAX_ATTEMPTS) the worker
    # settles the action without the ont.invoice write and records the error in the audit payload.
    from ct_actions.retry import MAX_ATTEMPTS

    erp_name = _seed_invoice(live_settings, "5", hold_comment=None)
    spec = FakeSpec(ActionType.HOLD_INVOICE)
    reg = {ActionType.HOLD_INVOICE.value: spec}
    erp = FakeErp()
    hold = request(
        conn,
        erp,
        reg,
        ActionType.HOLD_INVOICE.value,
        "ana.clerk",
        None,
        erp_name,
        {"hold_comment": "dup"},
        "dup",
        None,
        org_id=ORG_ID,
    )
    owner = connect_owner(live_settings)
    try:
        owner.execute("REVOKE UPDATE (on_hold, hold_comment) ON ont.invoice FROM ct_actions")
        owner.commit()
        spec.lookups.extend([True] * MAX_ATTEMPTS)
        start = datetime.now(UTC)
        for claim in range(MAX_ATTEMPTS):
            at = start + timedelta(seconds=claim * (live_settings.lease_s + 60))
            run_once(
                conn, erp, reg, sleep=lambda _s: None, action_id=hold.action_id, now=_clock(at)
            )
            if claim < MAX_ATTEMPTS - 1:
                assert _state(conn, hold.action_id) == "ACCEPTED"
    finally:
        owner.execute("GRANT UPDATE (on_hold, hold_comment) ON ont.invoice TO ct_actions")
        owner.commit()
        owner.close()
    assert _state(conn, hold.action_id) == "EXECUTED"
    assert _on_hold(live_settings, erp_name) is False
    recorded = _mirror_payloads(conn, hold.action_id)[-1]["ont_invoice_hold"]
    assert recorded == {
        "status": "error",
        "on_hold": True,
        "sqlstate": "42501",
        "error": "InsufficientPrivilege",
    }
    attempts = conn.execute(
        "SELECT state, attempts FROM ops.outbox WHERE action_id = %s", (hold.action_id,)
    ).fetchone()
    conn.commit()
    assert attempts is not None and attempts[0] != "pending" and attempts[1] == MAX_ATTEMPTS


def _clock(moment: datetime) -> Callable[[], datetime]:
    return lambda: moment
