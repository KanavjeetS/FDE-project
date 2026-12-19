"""G5.6 stale: a write is refused when the ERPNext `modified` timestamp changed between the
pre-check and the execution. The edit is an ordinary save on the invoice (frappe's own set_value,
which bumps `modified`) made after the request and before the worker runs."""

from __future__ import annotations

from ct_actions.states import State
from gate5.conftest import Invoices
from gate5.gate5_support import (
    Live,
    bench,
    drain,
    invoice_fields,
    outbox_of,
    request,
    run_tag,
    state_of,
)


def test_g5_6_a_change_between_precheck_and_execution_fails_the_action_as_stale(
    live: Live, conn, invoices: Invoices
) -> None:
    invoice = invoices.pick()
    name = str(invoice["name"])
    reason = run_tag("gate5 G5.6 stale")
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
    assert outcome.state is State.ACCEPTED, "the pre-check passed when the request was made"
    seen = invoice_fields(live.http, name)["modified"]

    # frappe's own save path of the document field: frappe.db.set_value(dt, dn, field, val) bumps
    # `modified` (update_modified defaults to True), which is what an ordinary edit does.
    bench(
        "frappe.db.set_value",
        {"dt": "Purchase Invoice", "dn": name, "field": "remarks", "val": reason},
    )
    assert invoice_fields(live.http, name)["modified"] != seen, "the ordinary edit bumped modified"

    drain(live, conn, outcome.action_id)
    state, detail = state_of(conn, outcome.action_id)
    assert state == "FAILED", f"the action failed, it is {state}"
    assert detail and "STALE" in detail.upper(), "the failure carries the stale reason"

    doc = invoice_fields(live.http, name)
    assert int(doc.get("on_hold") or 0) == 0, "nothing was written: the invoice is not on hold"
    rows = outbox_of(conn, outcome.action_id)
    assert rows and rows[-1][0] == "failed"
    assert all(s != "done" for s, _a, _c in rows), "no write was settled as done"
    invoices.taken.remove(name)
