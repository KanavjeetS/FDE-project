"""G5.5 segregation of duties: the approver of a purchase order cannot be its requester, and a value
limit refuses an approver whose limit is below the grand total."""

from __future__ import annotations

from ct_actions.states import State
from gate5.gate5_support import (
    SCENARIO_TS,
    Live,
    documents_with_action,
    drain,
    po_params,
    purchase_inputs,
    request,
    run_tag,
    state_of,
)


def _draft_po(live: Live, conn, *, rate: int, label: str) -> str:
    """A draft purchase order raised by the buyer, as a real action; returns its ERPNext name."""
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
    return str(row["name"])


def test_g5_5_an_approver_cannot_approve_a_purchase_order_they_requested(live: Live, conn) -> None:
    po_name = _draft_po(live, conn, rate=30, label="gate5 G5.5 own")
    outcome = request(
        live,
        conn,
        "approve_po",
        requester="alex.approver",
        approver="alex.approver",
        target=po_name,
        reason=run_tag("gate5 G5.5 own"),
    )
    assert outcome.state is State.REFUSED
    assert "own" in outcome.reason or "requester" in outcome.reason
    assert state_of(conn, outcome.action_id)[0] == "REFUSED"


def test_g5_5_an_approver_whose_limit_is_below_the_total_is_refused(live: Live, conn) -> None:
    po_name = _draft_po(live, conn, rate=1500, label="gate5 G5.5 limit")
    refused = request(
        live,
        conn,
        "approve_po",
        requester="ben.buyer",
        approver="sam.approver",
        target=po_name,
        reason=run_tag("gate5 G5.5 limit"),
    )
    assert refused.state is State.REFUSED
    assert "limit" in refused.reason
    assert state_of(conn, refused.action_id)[0] == "REFUSED"


def test_g5_5_an_approver_within_the_limit_approves_the_same_purchase_order(
    live: Live, conn
) -> None:
    po_name = _draft_po(live, conn, rate=1500, label="gate5 G5.5 within")
    approved = request(
        live,
        conn,
        "approve_po",
        requester="ben.buyer",
        approver="alex.approver",
        target=po_name,
        reason=run_tag("gate5 G5.5 within"),
    )
    assert approved.state is State.ACCEPTED
    assert drain(live, conn, approved.action_id) >= 1
    assert state_of(conn, approved.action_id)[0] == "EXECUTED"
