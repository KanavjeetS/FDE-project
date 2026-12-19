"""The HTTP ingress, end to end: hold and release of an invoice through the webhook (FastAPI
TestClient on the real app, the real service and the real ErpClient), with the duplicate retry
(200), the reused key (409), and a call without the bearer token (401)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient

from ct_actions.api import create_app
from ct_actions.catalogue import REGISTRY
from gate5.conftest import Invoices
from gate5.gate5_support import (
    Live,
    drain,
    invoice_fields,
    run_tag,
    state_of,
)


def _body(of_id: str, action: str, actor: str, name: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "of_action_id": of_id,
        "action_type": action,
        "actor_id": actor,
        "target_key": name,
        "contract_version": 1,
        "target_type": "Invoice",
        "erp_name": name,
        "params": params,
    }


def _latest_action(conn: Any, target: str, requester: str) -> str:
    """The id of the newest action row for this invoice requested by this person."""
    found = conn.execute(
        "SELECT id FROM ont.action WHERE target_key = %s AND requester_id = %s"
        " ORDER BY _loaded_at DESC LIMIT 1",
        (target, requester),
    ).fetchall()
    conn.commit()
    if len(found) != 1:
        raise AssertionError("the ingress did not create the action row")
    return str(found[0][0])


def _post(client: TestClient, token: str, action: str, body: dict[str, Any], key: str) -> Any:
    return client.post(
        f"/actions/{action}",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": key,
        },
    )


def test_g5_http_hold_and_release_through_the_webhook_with_retry_and_refusals(
    live: Live, conn, invoices: Invoices
) -> None:
    token = live.settings.actions_token
    assert token, "ACTIONS_TOKEN is set in .env"
    app = create_app(
        live.settings,
        conn_factory=live.conn,
        erp=live.erp,
        registry=REGISTRY,
        org_id=live.org_id,
    )
    client = TestClient(app)
    invoice = invoices.pick()
    name = str(invoice["name"])
    reason = run_tag("gate5 http hold")
    of_id = f"act.ct.{uuid4().hex}"
    hold_params = {"reason": reason, "exception_id": None}
    hold = _body(of_id, "HoldInvoice", "ana.clerk", name, hold_params)

    unauthenticated = client.post(
        "/actions/HoldInvoice",
        json=hold,
        headers={"Idempotency-Key": of_id},
    )
    assert unauthenticated.status_code == 401

    accepted = _post(client, token, "HoldInvoice", hold, of_id)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["of_action_id"] == of_id

    duplicate = _post(client, token, "HoldInvoice", hold, of_id)
    assert duplicate.status_code == 200, "the same request again is a duplicate, not a second hold"
    assert duplicate.json().get("duplicate") is True

    reused = dict(hold, params={"reason": reason + " changed", "exception_id": None})
    refused = _post(client, token, "HoldInvoice", reused, of_id)
    assert refused.status_code == 409, "a key reused with a different body is refused"
    assert refused.json().get("reason_code") == "ID_REUSED"

    # The ingress key lives in the ingress ledger; the action row is found by target and person.
    action_id = _latest_action(conn, name, "ana.clerk")
    assert drain(live, conn, action_id) >= 1
    assert state_of(conn, action_id)[0] == "EXECUTED"
    invoices.hold_noted(name)
    assert int(invoice_fields(live.http, name).get("on_hold") or 0) == 1

    release_id = f"act.ct.{uuid4().hex}"
    release = _body(
        release_id,
        "ReleaseInvoice",
        "mia.manager",
        name,
        {"override_reason": reason, "exceptions_resolved": False, "second_approver_id": None},
    )
    released = _post(client, token, "ReleaseInvoice", release, release_id)
    assert released.status_code == 202, released.text

    release_action = _latest_action(conn, name, "mia.manager")
    assert drain(live, conn, release_action) >= 1
    assert state_of(conn, release_action)[0] == "EXECUTED"
    assert int(invoice_fields(live.http, name).get("on_hold") or 0) == 0
    invoices.held.remove(name)
