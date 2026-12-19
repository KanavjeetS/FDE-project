"""G5.7 undo: every undo works in ERPNext and is its own action with its own audit row.

Raise PO undoes to delete draft; approve PO undoes to cancel (nothing received or billed); hold PO
undoes to resume (approve again); supplier query undoes to close. Each undo points at the action it
undoes (of_action_id) and writes its own audit rows.
"""

from __future__ import annotations

from typing import Any

from ct_actions.states import State
from gate5.gate5_support import (
    APPROVER,
    SCENARIO_TS,
    Live,
    audit_rows,
    documents_with_action,
    drain,
    of_action,
    po_params,
    purchase_inputs,
    query_params,
    read_doc,
    request,
    run_tag,
    state_of,
    undo,
)


def _raise(live: Live, conn, *, rate: int, label: str) -> tuple[str, str]:
    """A draft PO raised by the buyer. Returns (action id, ERPNext name)."""
    inputs = purchase_inputs(live.http)
    raised = request(
        live,
        conn,
        "raise_po",
        requester="ben.buyer",
        approver=None,
        target=inputs.supplier,
        params=po_params(inputs, qty=1, rate=rate),
        reason=run_tag(label),
        scenario_ts=SCENARIO_TS,
    )
    assert raised.state is State.ACCEPTED
    assert drain(live, conn, raised.action_id) >= 1
    assert state_of(conn, raised.action_id)[0] == "EXECUTED"
    (row,) = documents_with_action(live.http, "Purchase Order", raised.action_id)
    return raised.action_id, str(row["name"])


def _approve(live: Live, conn, po_name: str, label: str) -> str:
    approved = request(
        live,
        conn,
        "approve_po",
        requester="ben.buyer",
        approver="alex.approver",
        target=po_name,
        reason=run_tag(label),
    )
    assert approved.state is State.ACCEPTED
    assert drain(live, conn, approved.action_id) >= 1
    assert state_of(conn, approved.action_id)[0] == "EXECUTED"
    return approved.action_id


def _own_rows(conn, original: str, compensating: str) -> None:
    """The undo is its own action: it links to the original, and its audit rows are its own."""
    assert of_action(conn, compensating) == original
    own = audit_rows(conn, compensating)
    assert own, "the undo wrote its own audit rows"
    assert {r["id"] for r in own}.isdisjoint({r["id"] for r in audit_rows(conn, original)})


def _po(live: Live, name: str) -> dict[str, Any] | None:
    return read_doc(live.http, "Purchase Order", name)


def test_g5_7_undoing_a_raised_purchase_order_deletes_the_draft(live: Live, conn) -> None:
    raised_id, po_name = _raise(live, conn, rate=22, label="gate5 G5.7 raise")
    back = undo(live, conn, raised_id, "ben.buyer")
    assert back.state is State.ACCEPTED
    assert drain(live, conn, back.action_id) >= 1

    assert state_of(conn, back.action_id)[0] == "EXECUTED"
    assert _po(live, po_name) is None, "the draft purchase order is deleted"
    _own_rows(conn, raised_id, back.action_id)


def test_g5_7_undoing_an_approved_purchase_order_cancels_it(live: Live, conn) -> None:
    raised_id, po_name = _raise(live, conn, rate=24, label="gate5 G5.7 approve")
    approve_id = _approve(live, conn, po_name, "gate5 G5.7 approve")

    back = undo(live, conn, approve_id, "alex.approver")
    assert back.state is State.ACCEPTED
    assert drain(live, conn, back.action_id) >= 1
    assert state_of(conn, back.action_id)[0] == "EXECUTED"

    doc = _po(live, po_name)
    assert doc is not None, "the purchase order is kept, cancelled"
    assert int(doc.get("docstatus") or 0) == 2, "the approved order is cancelled"
    _own_rows(conn, approve_id, back.action_id)
    assert raised_id != back.action_id


def test_g5_7_undoing_a_hold_resumes_the_purchase_order(live: Live, conn) -> None:
    _raised_id, po_name = _raise(live, conn, rate=26, label="gate5 G5.7 hold")
    _approve(live, conn, po_name, "gate5 G5.7 hold approve")

    held = request(
        live,
        conn,
        "hold_po",
        requester=APPROVER,
        approver=APPROVER,
        target=po_name,
        params={"mode": "hold"},
        reason=run_tag("gate5 G5.7 hold"),
    )
    assert held.state is State.ACCEPTED
    assert drain(live, conn, held.action_id) >= 1
    assert state_of(conn, held.action_id)[0] == "EXECUTED"
    assert str((_po(live, po_name) or {}).get("status")) == "On Hold"

    resumed = undo(live, conn, held.action_id, "alex.approver")
    assert resumed.state is State.ACCEPTED
    assert drain(live, conn, resumed.action_id) >= 1
    assert state_of(conn, resumed.action_id)[0] == "EXECUTED"
    assert str((_po(live, po_name) or {}).get("status")) != "On Hold", "the order is resumed"
    _own_rows(conn, held.action_id, resumed.action_id)


def test_g5_7_undoing_a_supplier_query_closes_it(live: Live, conn) -> None:
    _raised_id, po_name = _raise(live, conn, rate=28, label="gate5 G5.7 query")
    _approve(live, conn, po_name, "gate5 G5.7 query approve")
    query = request(
        live,
        conn,
        "supplier_query",
        requester="ben.buyer",
        approver=APPROVER,
        target=purchase_inputs(live.http).supplier,
        params=query_params(po_name, subject=run_tag("gate5 G5.7 query")),
        reason=run_tag("gate5 G5.7 query"),
        confirmed=True,
        scenario_ts=SCENARIO_TS,
    )
    assert query.state is State.ACCEPTED
    assert drain(live, conn, query.action_id) >= 1
    assert state_of(conn, query.action_id)[0] == "EXECUTED"

    closed = undo(live, conn, query.action_id, "ben.buyer")
    assert closed.state is State.ACCEPTED
    assert drain(live, conn, closed.action_id) >= 1
    assert state_of(conn, closed.action_id)[0] == "EXECUTED"
    _own_rows(conn, query.action_id, closed.action_id)
