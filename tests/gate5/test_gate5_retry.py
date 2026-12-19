"""G5.2 retry: a lost response is confirmed by lookup, and the write happens once.

The wrapper lets the real ERPNext write happen and then raises ErpTimeout, which is what a lost
response looks like to the worker. The worker must find the document by its ct_action_id (lookup
before retry) and settle the action as done, with exactly one document in ERPNext.
"""

from __future__ import annotations

from ct_actions.states import State
from gate5.gate5_support import (
    APPROVER,
    SCENARIO_TS,
    Live,
    TimeoutAfterWrite,
    approved_po,
    documents_with_action,
    drain,
    outbox_of,
    po_params,
    purchase_inputs,
    query_params,
    raised_po,
    request,
    run_tag,
    state_of,
)

MAKE_EMAIL = "frappe.core.doctype.communication.email.make"


def test_g5_2_a_lost_purchase_order_is_found_by_lookup_and_written_once(live: Live, conn) -> None:
    inputs = purchase_inputs(live.http)
    lost = TimeoutAfterWrite(live.erp, "create_doc")
    outcome = request(
        live,
        conn,
        "raise_po",
        requester="ben.buyer",
        approver=None,
        target=inputs.supplier,
        params=po_params(inputs, qty=1, rate=40),
        reason=run_tag("gate5 G5.2 po"),
        erp=lost,
        scenario_ts=SCENARIO_TS,
    )
    assert outcome.state is State.ACCEPTED
    assert drain(live, conn, outcome.action_id, erp=lost) >= 1

    assert lost.fired == 1, "the response was lost once, on the first create"
    assert state_of(conn, outcome.action_id)[0] == "EXECUTED"
    documents = documents_with_action(live.http, "Purchase Order", outcome.action_id)
    assert len(documents) == 1, "lookup found the lost document: no second purchase order"
    # The lookup confirmed the write, so the row settles as done (no second create was sent).
    attempts = outbox_of(conn, outcome.action_id)
    assert attempts and attempts[-1][0] == "done"


def test_g5_2_a_lost_supplier_query_email_is_found_by_lookup_and_sent_once(
    live: Live, conn
) -> None:
    _action, po_name = raised_po(live, conn, rate=35, label="gate5 G5.2 po for query")
    approved_po(live, conn, po_name, label="gate5 G5.2 approve for query")

    lost = TimeoutAfterWrite(live.erp, "call_method")
    query = request(
        live,
        conn,
        "supplier_query",
        requester="ben.buyer",
        approver=APPROVER,
        target=purchase_inputs(live.http).supplier,
        params=query_params(po_name, subject=run_tag("gate5 G5.2 query")),
        reason=run_tag("gate5 G5.2 query"),
        erp=lost,
        confirmed=True,
        scenario_ts=SCENARIO_TS,
    )
    assert query.state is State.ACCEPTED
    assert drain(live, conn, query.action_id, erp=lost) >= 1

    # The oracle: the db-level lookup of the stored Communication (the REST list cannot see
    # Email-medium Communications from the service user). The unique index on ct_action_id keeps
    # it to one row, and the email.make call was fired exactly once.
    assert lost.fired == 1, "the email call was lost once"
    assert lost.dotted.count(MAKE_EMAIL) == 1, "email.make was called exactly once"
    assert state_of(conn, query.action_id)[0] == "EXECUTED"
    found = live.erp.find_by_action_id("Communication", query.action_id)
    assert found is not None, "lookup found the lost communication"
