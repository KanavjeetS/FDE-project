"""Gate 5, G5.1: hold, release and the undo round trip on real learner1 invoices.

Spec (PHASE_5_PLAN section 1): hold, then release, then undo-of-hold/release round trip on one real
invoice; ERPNext field `on_hold` and `hold_comment` change as expected, and no release date is ever
set. The over-10,000 EUR rule (second approver) is checked on a second invoice.
"""

from __future__ import annotations

from typing import Any

import psycopg

from gate5.conftest import Invoices
from gate5.gate5_support import (
    Live,
    audit_rows,
    comments_of,
    drain,
    invoice_fields,
    of_action,
    request,
    run_tag,
    state_of,
    undo,
)


def _no_release_date(doc: dict[str, Any]) -> None:
    assert not doc.get("release_date"), "a hold or release must never carry a release date"


def test_g5_1_hold_release_and_undo_round_trip(
    live: Live, invoices: Invoices, conn: psycopg.Connection[tuple[object, ...]]
) -> None:
    name = str(invoices.pick()["name"])
    assert invoice_fields(live.http, name)["on_hold"] == 0
    reason = run_tag("gate5 G5.1 hold")

    # 1. hold by the AP clerk
    invoices.hold_noted(name)
    hold = request(
        live,
        conn,
        "hold_invoice",
        requester="ana.clerk",
        approver=None,
        target=name,
        reason=reason,
        params={},
    )
    assert hold.state == "ACCEPTED", hold.reason
    drain(live, conn, hold.action_id)
    assert state_of(conn, hold.action_id)[0] == "EXECUTED"
    doc = invoice_fields(live.http, name)
    assert doc["on_hold"] == 1
    assert doc.get("hold_comment") == reason
    _no_release_date(doc)
    assert any(
        reason in str(c["content"]) for c in comments_of(live.http, "Purchase Invoice", name)
    )

    # 2. release by the AP manager (the invoice is at most 10,000 EUR, so one manager is enough)
    release = request(
        live,
        conn,
        "release_invoice",
        requester="mia.manager",
        approver="mia.manager",
        target=name,
        reason=run_tag("gate5 G5.1 release"),
        params={"second_approver": None},
    )
    assert release.state == "ACCEPTED", release.reason
    drain(live, conn, release.action_id)
    assert state_of(conn, release.action_id)[0] == "EXECUTED"
    doc = invoice_fields(live.http, name)
    assert doc["on_hold"] == 0
    _no_release_date(doc)

    # 3. undo of the release: the invoice is held again with the comment the release saved
    undo_release = undo(live, conn, release.action_id, actor="mia.manager")
    assert undo_release.state == "ACCEPTED", undo_release.reason
    drain(live, conn, undo_release.action_id)
    assert state_of(conn, undo_release.action_id)[0] == "EXECUTED"
    doc = invoice_fields(live.http, name)
    assert doc["on_hold"] == 1
    assert doc.get("hold_comment") == reason
    _no_release_date(doc)

    # 4. undo of that undo: released again, its own action, its own audit rows
    undo_hold = undo(live, conn, undo_release.action_id, actor="mia.manager")
    assert undo_hold.state == "ACCEPTED", undo_hold.reason
    drain(live, conn, undo_hold.action_id)
    assert state_of(conn, undo_hold.action_id)[0] == "EXECUTED"
    doc = invoice_fields(live.http, name)
    assert doc["on_hold"] == 0
    _no_release_date(doc)

    for action_id in (
        hold.action_id,
        release.action_id,
        undo_release.action_id,
        undo_hold.action_id,
    ):
        assert audit_rows(conn, action_id), f"no audit row for {action_id}"
    assert of_action(conn, undo_release.action_id) == release.action_id
    assert of_action(conn, undo_hold.action_id) == undo_release.action_id


def test_g5_1_over_ten_thousand_needs_a_second_manager(
    live: Live, invoices: Invoices, conn: psycopg.Connection[tuple[object, ...]]
) -> None:
    name = str(invoices.pick(over_ten_k=True)["name"])
    assert float(invoice_fields(live.http, name)["grand_total"]) > 10_000
    invoices.hold_noted(name)
    hold = request(
        live,
        conn,
        "hold_invoice",
        requester="ana.clerk",
        approver=None,
        target=name,
        reason=run_tag("gate5 G5.1 big hold"),
        params={},
    )
    assert hold.state == "ACCEPTED", hold.reason
    drain(live, conn, hold.action_id)
    assert invoice_fields(live.http, name)["on_hold"] == 1

    missing = request(
        live,
        conn,
        "release_invoice",
        requester="mia.manager",
        approver="mia.manager",
        target=name,
        reason="gate5 G5.1 big release",
        params={"second_approver": None},
    )
    assert missing.state == "REFUSED"
    assert missing.reason == "second_approver_missing"

    same = request(
        live,
        conn,
        "release_invoice",
        requester="mia.manager",
        approver="mia.manager",
        target=name,
        reason="gate5 G5.1 big release",
        params={"second_approver": "mia.manager"},
    )
    assert same.state == "REFUSED"
    assert same.reason == "second_approver_same_person"
    assert invoice_fields(live.http, name)["on_hold"] == 1

    both = request(
        live,
        conn,
        "release_invoice",
        requester="mia.manager",
        approver="mia.manager",
        target=name,
        reason="gate5 G5.1 big release",
        params={"second_approver": "mo.manager2"},
    )
    assert both.state == "ACCEPTED", both.reason
    drain(live, conn, both.action_id)
    assert state_of(conn, both.action_id)[0] == "EXECUTED"
    assert invoice_fields(live.http, name)["on_hold"] == 0
