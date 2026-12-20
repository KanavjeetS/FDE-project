"""G7.10: the human approval path on learner1 (PHASE_7_PLAN section 2, D14).

A proposal is stored through the run store (role ct_assistant_log), then a named person decides it
through review.decide. An approval reaches the action service's real ingress (the app the Gate 5
HTTP test uses, called in process), the hold executes on ERPNext, and a release goes through the
action service as well. A rejection stores its note and executes nothing.

The webhook has no ai_assisted field (D14), so the link to the run is the reason text, which
carries `ai_run=<run id>`, and the webhook's of_action_id, `ai-<run id>`. Both are asserted here.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from gate5.conftest import Invoices
from gate5.gate5_support import Live, drain, invoice_fields, run_tag, state_of
from gate5.gate5_support import request as service_request

from ct_actions.api import create_app
from ct_actions.catalogue import REGISTRY
from ct_assistant import review, wiring
from ct_assistant.config import Settings
from ct_assistant.store import PgRunStore, RunRecord

APPROVER: str = "ana.clerk"  # AP clerk in actions/config/authority.json: may hold an invoice
RELEASER: str = "mia.manager"  # AP manager: may release, and is the second approver
OBJECT_KEY_SQL: str = (
    "SELECT object_key FROM ont.external_id"
    " WHERE system = 'erpnext' AND external_name = %s AND object_key LIKE 'inv.%%'"
)


class _InProcess(httpx.BaseTransport):
    """Sends the action client's HTTP calls into the ingress app, in process (as Gate 5 does)."""

    def __init__(self, client: TestClient) -> None:
        self._client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in {"host", "content-length"}
        }
        reply = self._client.request(
            request.method, str(request.url), content=request.content, headers=headers
        )
        return httpx.Response(
            reply.status_code,
            headers={"content-type": "application/json"},
            content=reply.content,
            request=request,
        )


class _NoCall(httpx.BaseTransport):
    """A transport that fails the test if anything is sent: the rejected path must send nothing."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise AssertionError("the action service was called for a rejected proposal")


def _actions(live: Live) -> review.ActionsClient:
    app = create_app(
        live.settings,
        conn_factory=live.conn,
        erp=live.erp,
        registry=REGISTRY,
        org_id=live.org_id,
    )
    return review.ActionsClient(
        base_url="http://testserver",
        token=live.settings.actions_token,
        transport=_InProcess(TestClient(app)),
    )


def _projected_invoice(invoices: Invoices, db: Any) -> tuple[str, str]:
    """(ERPNext name, ontology key) of the next free learner1 invoice that ont has projected."""
    for _ in range(len(invoices.candidates)):
        name = str(invoices.pick()["name"])
        found = db.fetch(OBJECT_KEY_SQL, (name,))
        if found:
            return name, str(found[0]["object_key"])
    pytest.skip("no free learner1 invoice is projected into ont.external_id")
    raise AssertionError("unreachable")


def _propose_hold(store: PgRunStore, object_key: str, reason: str) -> str:
    """Store one proposal (a HoldInvoice on an ontology invoice), as the run path would."""
    run_id = f"ar-{uuid4().hex[:24]}"
    output = {
        "facts": [],
        "diagnosis": "Gate 7 test proposal: hold for review.",
        "proposed_action": {
            "type": "HoldInvoice",
            "target_key": object_key,
            "params": {"reason": reason, "exception_id": None},
        },
        "draft_email": None,
        "missing_information": [],
        "confidence": "MEDIUM",
        "cited_fact_ids": [],
    }
    store.save(
        RunRecord(
            run_id=run_id,
            exception_id=None,
            case_ref=f"gate7-{run_id}",
            provider="fake",
            model="gate7-test-model",
            prompt_sha256=hashlib.sha256(run_id.encode("utf-8")).hexdigest(),
            input={"tool_results": []},
            output=output,
            validation={"ok": True, "violations": []},
            status="PROPOSED",
            tokens_in=0,
            tokens_out=0,
            cost_usd=Decimal("0"),
            latency_ms=0,
        )
    )
    return run_id


def _actions_of_webhook(
    conn: psycopg.Connection[tuple[object, ...]], of_action_id: str
) -> list[Any]:
    """The action rows the webhook created for this of_action_id. The ingress records the mapping in
    ops.webhook_request (its own idempotency record); the action row gets its own id (act.ct.*)."""
    found = conn.execute(
        "SELECT a.id, a.requester_id, a.reason FROM ops.webhook_request w"
        " JOIN ont.action a ON a.id = w.action_id WHERE w.of_action_id = %s",
        (of_action_id,),
    ).fetchall()
    conn.commit()
    return list(found)


def _verdicts(settings: Settings, run_id: str) -> list[tuple[str, str, str | None]]:
    """(person, verdict, note) of every verdict on the run, read through the log role."""
    conn = wiring.log_connect(settings)()
    try:
        rows = conn.execute(
            "SELECT person, verdict, note FROM ops.assistant_feedback WHERE run_id = %s"
            " ORDER BY id",
            (run_id,),
        ).fetchall()
        conn.commit()
    finally:
        conn.close()
    return [(str(p), str(v), None if n is None else str(n)) for p, v, n in rows]


def test_g7_10_an_approved_proposal_holds_then_releases_an_invoice_through_the_service(
    live: Live, invoices: Invoices, conn: Any
) -> None:
    settings = Settings.from_env(live.base)
    db = wiring.tool_db(settings)
    store = wiring.run_store(settings)
    name, object_key = _projected_invoice(invoices, db)
    invoices.hold_noted(name)
    reason = run_tag("gate7 G7.10 hold")
    run_id = _propose_hold(store, object_key, reason)

    outcome = review.decide(
        review.Decision(run_id=run_id, person=APPROVER, verdict="approve"),
        store=store,
        actions=_actions(live),
        erp_names=wiring.PgErpNames(db),
    )
    assert outcome.status == "APPROVED", outcome.reason
    assert outcome.of_action_id == f"ai-{run_id}"
    stored = store.get(run_id)
    assert stored is not None and stored.status == "APPROVED"

    rows = _actions_of_webhook(conn, f"ai-{run_id}")
    assert len(rows) == 1, "one action row for the approved proposal"
    action_id, requester, action_reason = str(rows[0][0]), str(rows[0][1]), str(rows[0][2])
    assert requester == APPROVER, "the approving person is the requester"
    assert f"ai_run={run_id}" in action_reason

    assert drain(live, conn, action_id) >= 1
    assert state_of(conn, action_id)[0] == "EXECUTED"
    held = invoice_fields(live.http, name)
    assert held["on_hold"] == 1
    assert f"ai_run={run_id}" in str(held.get("hold_comment"))
    assert _verdicts(settings, run_id) == [(APPROVER, "approve", None)]

    released = service_request(
        live,
        conn,
        "release_invoice",
        requester=RELEASER,
        approver=RELEASER,
        target=name,
        reason=run_tag("gate7 G7.10 release"),
        params={"second_approver": None},
    )
    assert released.state == "ACCEPTED", released.reason
    drain(live, conn, released.action_id)
    assert state_of(conn, released.action_id)[0] == "EXECUTED"
    assert invoice_fields(live.http, name)["on_hold"] == 0


def test_g7_10_a_rejected_proposal_stores_its_note_and_executes_nothing(
    live: Live, invoices: Invoices, conn: Any
) -> None:
    settings = Settings.from_env(live.base)
    db = wiring.tool_db(settings)
    store = wiring.run_store(settings)
    name, object_key = _projected_invoice(invoices, db)
    before = invoice_fields(live.http, name)["on_hold"]
    run_id = _propose_hold(store, object_key, run_tag("gate7 G7.10 reject"))
    note = f"Not a hold case: the invoice is paid in full ({run_tag('gate7')})."

    outcome = review.decide(
        review.Decision(run_id=run_id, person=APPROVER, verdict="reject", note=note),
        store=store,
        actions=_no_call_client(),
        erp_names=wiring.PgErpNames(db),
    )
    assert outcome.status == "REJECTED", outcome.reason
    stored = store.get(run_id)
    assert stored is not None and stored.status == "REJECTED"
    assert _actions_of_webhook(conn, f"ai-{run_id}") == []
    assert invoice_fields(live.http, name)["on_hold"] == before
    assert _verdicts(settings, run_id) == [(APPROVER, "reject", note)]


def _no_call_client() -> review.ActionsClient:
    return review.ActionsClient(
        base_url="http://testserver",
        token="not-used",  # noqa: S106 - a test double; nothing is sent
        transport=_NoCall(),
    )
