"""G5.3 audit: every ERPNext write has an audit row, the hash chain verifies, and the application
role cannot change or remove an audit record."""

from __future__ import annotations

import psycopg
import pytest

from ct_actions.audit_writer import verify_chain
from ct_actions.states import State
from gate5.conftest import Invoices
from gate5.gate5_support import (
    Live,
    audit_rows,
    drain,
    outbox_of,
    request,
    run_tag,
    state_of,
)


def test_g5_3_every_write_has_an_audit_row_and_the_chain_verifies(
    live: Live, conn, invoices: Invoices
) -> None:
    invoice = invoices.pick()
    name = str(invoice["name"])
    reason = run_tag("gate5 G5.3 audit")
    outcome = request(
        live,
        conn,
        "hold_invoice",
        requester="ana.clerk",
        approver=None,
        target=name,
        params={"hold_comment": reason},
        reason=reason,
    )
    assert outcome.state is State.ACCEPTED
    assert drain(live, conn, outcome.action_id) >= 1
    assert state_of(conn, outcome.action_id)[0] == "EXECUTED"
    invoices.hold_noted(name)

    # "sent": ERPNext accepted the write; "done": a lost answer was confirmed by lookup. Both wrote.
    writes = [row for row in outbox_of(conn, outcome.action_id) if row[0] in ("sent", "done")]
    assert writes, "the hold wrote to ERPNext"
    records = audit_rows(conn, outcome.action_id)
    assert len(records) >= len(writes), "at least one audit row for each ERPNext write"
    assert all(r["payload"] for r in records), "every audit row has its payload stored"

    check = verify_chain(conn)
    assert check.ok, "the hash chain of ont.audit_record verifies from the first record"


def test_g5_3_the_application_role_cannot_update_or_delete_audit_records(live: Live, conn) -> None:
    (record_id,) = conn.execute(
        "SELECT id FROM ont.audit_record ORDER BY created_at, id LIMIT 1"
    ).fetchone()
    conn.commit()

    with pytest.raises(psycopg.Error):
        conn.execute("UPDATE ont.audit_record SET hash = hash WHERE id = %s", (record_id,))
    conn.rollback()
    with pytest.raises(psycopg.Error):
        conn.execute("DELETE FROM ont.audit_record WHERE id = %s", (record_id,))
    conn.rollback()
    with pytest.raises(psycopg.Error):
        conn.execute(
            "UPDATE ops.audit_payload SET payload = payload WHERE audit_id = %s", (record_id,)
        )
    conn.rollback()
    with pytest.raises(psycopg.Error):
        conn.execute("DELETE FROM ops.audit_payload WHERE audit_id = %s", (record_id,))
    conn.rollback()

    assert verify_chain(conn).ok, "a refused change left the chain intact"
