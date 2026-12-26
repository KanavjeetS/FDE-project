"""The action proxy (PHASE_6_PLAN section 4): pre-check, the webhook write, the state read, triage
and the clock. The browser never sees ACTIONS_TOKEN; the actor is always the session user. The
action service is faked at HTTP level with httpx.MockTransport."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from webapi_support import TOKEN, FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.actions_client import ActionsClient
from ct_webapi.app import create_app

EXTERNAL = "SELECT external_name FROM ont.external_id"
LEDGER = "FROM ops.webhook_request w LEFT JOIN ont.action a"
INVOICE = "inv.bpi.2000000005_00002.0001"
SUPPLIER = "sup.bpi.vendorID_0003"
EXC = "exc.r1.2000000005_00002"


class Service:
    """Records every request the BFF makes to the action service and answers by path."""

    def __init__(self, answers: dict[str, tuple[int, dict[str, Any]]] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any], httpx.Headers]] = []
        self.answers = answers or {}
        self.error: Exception | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.error is not None:
            raise self.error
        payload: dict[str, Any] = json.loads(request.content) if request.content else {}
        self.calls.append((request.url.path, payload, request.headers))
        for path, (status, reply) in self.answers.items():
            if request.url.path == path:
                if "of_action_id" in reply and reply["of_action_id"] is None:
                    reply = {**reply, "of_action_id": payload.get("of_action_id")}
                return httpx.Response(status, json=reply)
        return httpx.Response(
            200, json={"ok": True, "reason_code": "allowed", "message": "Pre-check passed"}
        )


def _client(service: Service, **answers: Any) -> tuple[TestClient, str, FakeConn]:
    base: dict[str, Any] = {EXTERNAL: [[("PINV-0001",)]]}
    base.update(answers)
    conn = FakeConn(base)
    settings = make_settings()
    actions = ActionsClient(
        settings.actions_url, settings.actions_token, transport=httpx.MockTransport(service)
    )
    client = TestClient(create_app(settings, pool=FakePool(conn), actions=actions))
    csrf = login(client, settings)
    return client, csrf, conn


def _hold(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "action_type": "HoldInvoice",
        "target_key": INVOICE,
        "exception_id": EXC,
        "params": {"reason": "Price differs from PO"},
    }
    body.update(changes)
    return body


def test_the_action_routes_need_a_session_and_the_csrf_header() -> None:
    settings = make_settings()
    anon = TestClient(create_app(settings, pool=FakePool(FakeConn({})), actions=None))
    assert anon.post("/api/actions/precheck", json=_hold()).status_code == 401
    client, _csrf, _ = _client(Service())
    response = client.post("/api/actions/precheck", json=_hold())
    assert response.status_code == 403
    assert response.json() == {"reason_code": "CSRF_FAILED"}


def test_precheck_sends_the_webhook_shape_with_the_session_actor() -> None:
    service = Service()
    client, csrf, _ = _client(service)
    response = client.post("/api/actions/precheck", json=_hold(), headers={"X-CT-CSRF": csrf})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "reason_code": "allowed", "message": "Pre-check passed"}
    path, body, headers = service.calls[0]
    assert path == "/actions/HoldInvoice/precheck"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert body["actor_id"] == "mia.manager"
    assert body["target_key"] == INVOICE
    assert body["target_type"] == "Invoice"
    assert body["erp_name"] == "PINV-0001"
    assert body["contract_version"] == 1
    assert body["params"]["reason"] == "Price differs from PO"
    assert body["params"]["exception_id"] == EXC


def test_the_params_carry_every_documented_key_and_drop_the_rest() -> None:
    service = Service()
    client, csrf, _ = _client(service)
    client.post(
        "/api/actions/precheck",
        json=_hold(params={"reason": "x", "not_a_param": "y"}),
        headers={"X-CT-CSRF": csrf},
    )
    params = service.calls[0][1]["params"]
    assert set(params) == {"reason", "exception_id"}


def test_an_unknown_action_type_is_refused_by_field() -> None:
    client, csrf, _ = _client(Service())
    response = client.post(
        "/api/actions/precheck",
        json=_hold(action_type="DeleteEverything"),
        headers={"X-CT-CSRF": csrf},
    )
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "action_type"}


def test_a_supplier_target_has_no_erp_name_and_no_lookup() -> None:
    service = Service()
    client, csrf, conn = _client(service)
    client.post(
        "/api/actions/precheck",
        json={
            "action_type": "OpenSupplierQuery",
            "target_key": SUPPLIER,
            "params": {"subject": "Q"},
        },
        headers={"X-CT-CSRF": csrf},
    )
    body = service.calls[0][1]
    assert body["target_type"] == "Supplier"
    assert body["erp_name"] is None
    assert not [sql for sql, _ in conn.calls if EXTERNAL in sql]


def test_a_post_is_accepted_with_a_fresh_of_action_id_used_as_idempotency_key() -> None:
    service = Service(
        {
            "/actions/HoldInvoice": (
                202,
                {"status": "accepted", "of_action_id": None, "duplicate": False},
            )
        }
    )
    client, csrf, _ = _client(service)
    response = client.post("/api/actions", json=_hold(), headers={"X-CT-CSRF": csrf})
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "accepted"
    assert body["reason_code"] is None
    assert body["of_action_id"].startswith("wb-")
    _path, payload, headers = service.calls[0]
    assert headers["Idempotency-Key"] == body["of_action_id"]
    assert payload["of_action_id"] == body["of_action_id"]


def test_a_refused_post_passes_the_reason_back_as_409() -> None:
    service = Service(
        {"/actions/HoldInvoice": (409, {"status": "refused", "reason_code": "NOT_AUTHORISED"})}
    )
    client, csrf, _ = _client(service)
    response = client.post("/api/actions", json=_hold(), headers={"X-CT-CSRF": csrf})
    assert response.status_code == 409
    assert response.json()["status"] == "refused"
    assert response.json()["reason_code"] == "NOT_AUTHORISED"
    assert response.json()["of_action_id"].startswith("wb-")


def test_a_service_5xx_is_502_actions_unavailable() -> None:
    service = Service({"/actions/HoldInvoice": (503, {"detail": "down"})})
    client, csrf, _ = _client(service)
    response = client.post("/api/actions", json=_hold(), headers={"X-CT-CSRF": csrf})
    assert response.status_code == 502
    assert response.json() == {"reason_code": "ACTIONS_UNAVAILABLE"}


def test_a_transport_failure_is_502_and_leaks_no_detail() -> None:
    service = Service()
    service.error = httpx.ConnectError("connect to 10.1.2.3 failed secret-host")
    client, csrf, _ = _client(service)
    response = client.post("/api/actions/precheck", json=_hold(), headers={"X-CT-CSRF": csrf})
    assert response.status_code == 502
    assert response.json() == {"reason_code": "ACTIONS_UNAVAILABLE"}
    assert "secret-host" not in response.text


def test_the_state_of_an_action_comes_from_the_ledger() -> None:
    client, _csrf, _ = _client(
        Service(), **{LEDGER: [[("act.1", "EXECUTED", None, "mia.manager", None)]]}
    )
    response = client.get("/api/actions/wb-abc")
    assert response.status_code == 200
    assert response.json() == {
        "of_action_id": "wb-abc",
        "action_id": "act.1",
        "state": "EXECUTED",
        "reason": None,
    }


def test_an_accepted_request_with_no_action_row_yet_is_accepted() -> None:
    client, _csrf, _ = _client(Service(), **{LEDGER: [[(None, None, None, "mia.manager", None)]]})
    response = client.get("/api/actions/wb-abc")
    assert response.status_code == 200
    assert response.json()["state"] == "ACCEPTED"
    assert response.json()["action_id"] is None


def test_an_unknown_of_action_id_is_not_found() -> None:
    client, _csrf, _ = _client(Service(), **{LEDGER: [[]]})
    response = client.get("/api/actions/wb-missing")
    assert response.status_code == 404
    assert response.json() == {"reason_code": "ACTION_NOT_FOUND"}


def test_triage_sends_the_session_user_as_actor_and_returns_the_documented_fields() -> None:
    service = Service(
        {
            "/triage": (
                200,
                {
                    "status": "executed",
                    "action_id": "act.9",
                    "state": "EXECUTED",
                    "reason_code": "allowed",
                    "audit_id": "aud.9",
                    "internal": "dropped",
                },
            )
        }
    )
    client, csrf, _ = _client(service)
    response = client.post(
        "/api/triage", json={"exception_id": EXC, "op": "assign"}, headers={"X-CT-CSRF": csrf}
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "executed",
        "action_id": "act.9",
        "state": "EXECUTED",
        "reason_code": "allowed",
        "audit_id": "aud.9",
    }
    _path, payload, headers = service.calls[0]
    assert payload == {"exception_id": EXC, "op": "assign", "actor_id": "mia.manager"}
    assert headers["Idempotency-Key"].startswith("wb-")


def test_a_triage_refusal_is_passed_back_as_409() -> None:
    service = Service(
        {
            "/triage": (
                409,
                {
                    "status": "refused",
                    "action_id": "act.2",
                    "state": "REFUSED",
                    "reason_code": "LIMIT_EXCEEDED",
                    "audit_id": "aud.2",
                },
            )
        }
    )
    client, csrf, _ = _client(service)
    response = client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "dismiss", "label": "DATA_ERROR"},
        headers={"X-CT-CSRF": csrf},
    )
    assert response.status_code == 409
    assert response.json()["reason_code"] == "LIMIT_EXCEEDED"


def test_a_triage_on_an_unknown_exception_is_404() -> None:
    service = Service({"/triage": (404, {"reason_code": "EXCEPTION_NOT_FOUND"})})
    client, csrf, _ = _client(service)
    response = client.post(
        "/api/triage", json={"exception_id": EXC, "op": "assign"}, headers={"X-CT-CSRF": csrf}
    )
    assert response.status_code == 404
    assert response.json() == {"reason_code": "EXCEPTION_NOT_FOUND"}


def test_snooze_needs_a_future_until_and_dismiss_needs_a_known_label() -> None:
    client, csrf, _ = _client(Service())
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    later = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    past_snooze = client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "snooze", "until": past},
        headers={"X-CT-CSRF": csrf},
    )
    assert past_snooze.json() == {"reason_code": "INVALID_REQUEST", "field": "until"}
    bad_label = client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "dismiss", "label": "BAD"},
        headers={"X-CT-CSRF": csrf},
    )
    assert bad_label.json() == {"reason_code": "INVALID_REQUEST", "field": "label"}
    label_on_assign = client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "assign", "label": "DATA_ERROR"},
        headers={"X-CT-CSRF": csrf},
    )
    assert label_on_assign.json() == {"reason_code": "INVALID_REQUEST", "field": "label"}
    good_snooze = client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "snooze", "until": later},
        headers={"X-CT-CSRF": csrf},
    )
    assert good_snooze.status_code == 200


def test_the_clock_proxy_sends_the_actor_and_checks_the_value() -> None:
    service = Service(
        {
            "/clock": (
                200,
                {
                    "status": "executed",
                    "action_id": "act.c",
                    "state": "EXECUTED",
                    "reason_code": "allowed",
                    "audit_id": "aud.c",
                },
            )
        }
    )
    client, csrf, _ = _client(service)
    ok = client.post(
        "/api/admin/clock", json={"op": "advance", "value": 3}, headers={"X-CT-CSRF": csrf}
    )
    assert ok.status_code == 200
    _path, payload, headers = service.calls[0]
    assert payload == {"actor_id": "mia.manager", "op": "advance", "value": 3}
    assert headers["Idempotency-Key"].startswith("wb-")
    assert client.post(
        "/api/admin/clock", json={"op": "advance"}, headers={"X-CT-CSRF": csrf}
    ).json() == {
        "reason_code": "INVALID_REQUEST",
        "field": "value",
    }
    assert (
        client.post(
            "/api/admin/clock", json={"op": "advance", "value": 0}, headers={"X-CT-CSRF": csrf}
        ).status_code
        == 422
    )
    assert client.post(
        "/api/admin/clock", json={"op": "freeze", "value": 2}, headers={"X-CT-CSRF": csrf}
    ).json() == {
        "reason_code": "INVALID_REQUEST",
        "field": "value",
    }


def test_a_clock_service_error_is_502() -> None:
    service = Service({"/clock": (500, {})})
    client, csrf, _ = _client(service)
    response = client.post("/api/admin/clock", json={"op": "freeze"}, headers={"X-CT-CSRF": csrf})
    assert response.status_code == 502
    assert response.json() == {"reason_code": "ACTIONS_UNAVAILABLE"}


# --- the browser cannot name an approver (review finding 1, HIGH) ---

IDENTITY_REFUSALS = [
    (
        {
            "action_type": "ReleaseInvoice",
            "target_key": INVOICE,
            "params": {
                "override_reason": "Checked",
                "exceptions_resolved": True,
                "second_approver_id": "mo.manager2",
            },
        },
        "params.second_approver_id",
    ),
    (
        {
            "action_type": "ReleaseInvoice",
            "target_key": INVOICE,
            "params": {
                "override_reason": "Checked",
                "exceptions_resolved": True,
                "second_approver_id": None,
            },
        },
        "params.second_approver_id",
    ),
    (
        {
            "action_type": "RaisePurchaseOrder",
            "target_key": SUPPLIER,
            "params": {
                "material_key": "mat.bpi.4",
                "quantity": 2,
                "unit_price_eur": 10.5,
                "approver_id": "alex.approver",
            },
        },
        "params.approver_id",
    ),
    (
        {
            "action_type": "OpenSupplierQuery",
            "target_key": SUPPLIER,
            "params": {"subject": "Q", "body": "B", "draft_approved_by": "mia.manager"},
        },
        "params.draft_approved_by",
    ),
    # a named approver of another action type is refused too, not silently dropped
    (
        {
            "action_type": "HoldInvoice",
            "target_key": INVOICE,
            "params": {"reason": "Check", "approver_id": "alex.approver"},
        },
        "params.approver_id",
    ),
    (
        {
            "action_type": "ApprovePurchaseOrder",
            "target_key": "po.bpi.2000000005_00002.0001",
            "params": {"comment": "ok", "second_approver_id": None},
        },
        "params.second_approver_id",
    ),
]


@pytest.mark.parametrize(("body", "field"), IDENTITY_REFUSALS)
@pytest.mark.parametrize("path", ["/api/actions/precheck", "/api/actions"])
def test_a_request_that_names_an_approver_is_refused_and_never_forwarded(
    body: dict[str, Any], field: str, path: str
) -> None:
    service = Service()
    client, csrf, _ = _client(service)
    response = client.post(path, json=body, headers={"X-CT-CSRF": csrf})
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": field}
    assert service.calls == []


def test_a_release_without_a_named_second_approver_is_sent_with_null_from_the_bff() -> None:
    service = Service()
    client, csrf, _ = _client(service)
    body = {
        "action_type": "ReleaseInvoice",
        "target_key": INVOICE,
        "params": {"override_reason": "Checked", "exceptions_resolved": True},
    }
    response = client.post("/api/actions/precheck", json=body, headers={"X-CT-CSRF": csrf})
    assert response.status_code == 200
    assert service.calls[0][1]["params"]["second_approver_id"] is None


# --- only the creator (or an AP manager) reads an action (review finding 6, LOW) ---


def test_the_creator_of_an_action_reads_it_and_no_one_else_does() -> None:
    settings = make_settings()
    row = [[("act.1", "EXECUTED", None, "ana.clerk", None)]]
    client, _csrf, _ = _client(Service(), **{LEDGER: row})
    login(client, settings, user_code="ana.clerk", roles=("AP_CLERK",))
    assert client.get("/api/actions/wb-abc").status_code == 200
    login(client, settings, user_code="ben.buyer", roles=("BUYER",))
    other = client.get("/api/actions/wb-abc")
    assert other.status_code == 404
    assert other.json() == {"reason_code": "ACTION_NOT_FOUND"}


def test_an_ap_manager_reads_any_action() -> None:
    row = [[("act.1", "EXECUTED", None, "ana.clerk", None)]]
    client, _csrf, _ = _client(Service(), **{LEDGER: row})
    assert client.get("/api/actions/wb-abc").status_code == 200  # _client signs in as the manager


def test_an_approval_is_read_by_its_approver_only() -> None:
    settings = make_settings()
    row = [[("act.2", "EXECUTED", None, "", "alex.approver")]]
    client, _csrf, _ = _client(Service(), **{LEDGER: row})
    login(client, settings, user_code="alex.approver", roles=("APPROVER",))
    assert client.get("/api/actions/wb-abc").status_code == 200
    login(client, settings, user_code="ben.buyer", roles=("BUYER",))
    assert client.get("/api/actions/wb-abc").status_code == 404


# --- the browser's Idempotency-Key reaches the service, namespaced by person (review finding 5) ---


def _clock_keys(service: Service) -> list[str]:
    return [headers["Idempotency-Key"] for path, _, headers in service.calls if path == "/clock"]


def test_a_retry_with_the_same_client_key_reaches_the_service_under_one_key() -> None:
    # a double-click or a retry after a 502 must not move the clock twice
    service = Service()
    client, csrf, _ = _client(service)
    headers = {"X-CT-CSRF": csrf, "Idempotency-Key": "client-key-0001"}
    body = {"op": "advance", "value": 30}
    assert client.post("/api/admin/clock", json=body, headers=headers).status_code == 200
    assert client.post("/api/admin/clock", json=body, headers=headers).status_code == 200
    keys = _clock_keys(service)
    assert len(keys) == 2
    assert keys[0] == keys[1]
    assert keys[0].startswith("wb-")


def test_without_a_client_key_each_request_still_gets_its_own_key() -> None:
    service = Service()
    client, csrf, _ = _client(service)
    body = {"op": "advance", "value": 30}
    client.post("/api/admin/clock", json=body, headers={"X-CT-CSRF": csrf})
    client.post("/api/admin/clock", json=body, headers={"X-CT-CSRF": csrf})
    keys = _clock_keys(service)
    assert len(keys) == 2 and keys[0] != keys[1]


def test_the_same_client_key_from_another_person_is_a_different_service_key() -> None:
    # a key guessed or copied by one person must not reach another person's answer
    service = Service()
    client, csrf, _ = _client(service)
    same_key = "client-key-0002"
    client.post(
        "/api/admin/clock",
        json={"op": "freeze"},
        headers={"X-CT-CSRF": csrf, "Idempotency-Key": same_key},
    )
    other_csrf = login(client, make_settings(), user_code="ana.clerk", roles=("AP_CLERK",))
    client.post(
        "/api/triage",
        json={"exception_id": EXC, "op": "dismiss"},
        headers={"X-CT-CSRF": other_csrf, "Idempotency-Key": same_key},
    )
    first_person = _clock_keys(service)[0]
    second_person = next(h["Idempotency-Key"] for path, _, h in service.calls if path == "/triage")
    assert first_person != second_person


def test_a_malformed_client_key_is_422_and_nothing_is_sent() -> None:
    service = Service()
    client, csrf, _ = _client(service)
    response = client.post(
        "/api/admin/clock",
        json={"op": "freeze"},
        headers={"X-CT-CSRF": csrf, "Idempotency-Key": "not a key!"},
    )
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "Idempotency-Key"}
    assert _clock_keys(service) == []
