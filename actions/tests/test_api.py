"""Tests for the HTTP ingress (PHASE_5_PLAN A11, A12; docs/API.md "Action webhook").

The app is built with `create_app` and fakes: `FakeConn` stands in for the database connection,
`FakeErp` and `FakeSpec` (doubles.py) for ERPNext and the catalogue, and `service.request` /
`service.undo` are replaced by a recorder, so the mapping of fields is what is under test. No
network, no database, no real token: the bearer is a sentinel string.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from doubles import FakeErp, FakeSpec
from fastapi.testclient import TestClient

from ct_actions import api, service
from ct_actions.authority import ActionType
from ct_actions.config import ConfigError, Settings
from ct_actions.service import ActionStateError, Outcome
from ct_actions.states import State

TOKEN = "sentinel-actions-token-api-5-6"  # noqa: S105 (a test double, not a credential)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ORG = "org.ct.test"
ACTION_ID = "act.fixture.000001"
HEX32 = re.compile(r"[0-9a-f]{32}")

ACTORS = {
    "HoldInvoice": "ana.clerk",
    "ReleaseInvoice": "mia.manager",
    "RaisePurchaseOrder": "ben.buyer",
    "ApprovePurchaseOrder": "alex.approver",
    "OpenSupplierQuery": "ben.buyer",
}
# action -> (target_type, erp_name, target_key, params), the values of a well-formed webhook body
DEFAULTS: dict[str, tuple[str, str | None, str, dict[str, Any]]] = {
    "HoldInvoice": (
        "Invoice",
        "ACC-PINV-2018-00042",
        "inv.bpi.1",
        {"reason": "Price differs from PO", "exception_id": None},
    ),
    "ReleaseInvoice": (
        "Invoice",
        "ACC-PINV-2018-00042",
        "inv.bpi.1",
        {
            "override_reason": "Checked with supplier",
            "exceptions_resolved": None,
            "second_approver_id": None,
        },
    ),
    "RaisePurchaseOrder": (
        "Supplier",
        None,
        "sup.bpi.9",
        {
            "material_key": "mat.bpi.4",
            "quantity": 2,
            "unit_price_eur": 10.5,
            "approver_id": "alex.approver",
            "requisition_key": None,
        },
    ),
    "ApprovePurchaseOrder": ("PurchaseOrder", "PO-0001", "po.bpi.1", {"comment": "Within budget"}),
    "OpenSupplierQuery": (
        "Supplier",
        None,
        "sup.bpi.9",
        {
            "subject": "Missing delivery note",
            "body": "Please send the delivery note",
            "draft_approved_by": "mia.manager",
        },
    ),
}


def make_body(action: str, **overrides: Any) -> dict[str, Any]:
    target_type, erp_name, target_key, params = DEFAULTS[action]
    body: dict[str, Any] = {
        "contract_version": 1,
        "of_action_id": ACTION_ID,
        "action_type": action,
        "actor_id": ACTORS[action],
        "target_type": target_type,
        "target_key": target_key,
        "erp_name": erp_name,
        "params": dict(params),
    }
    body.update(overrides)
    return body


class FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class FakeConn:
    """Stands in for a psycopg connection. The ingress runs three statements on it: the advisory
    lock, the read of ops.webhook_request and its insert. `store` is that table, shared by every
    connection of a test the way the database shares it. A transaction commits only when its block
    ends without an error."""

    def __init__(self, store: dict[str, tuple[str, str]] | None = None) -> None:
        self.store: dict[str, tuple[str, str]] = {} if store is None else store
        self.statements: list[str] = []
        self.commits = 0
        self.closed = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield
        self.commits += 1

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.statements.append(sql)
        if "pg_advisory_xact_lock" in sql:
            return FakeResult([])
        if sql.startswith("SELECT body_sha256"):
            found = self.store.get(params[0])
            return FakeResult([found] if found is not None else [])
        if sql.startswith("INSERT INTO ops.webhook_request"):
            of_action_id, digest, action_id = params
            if of_action_id in self.store:
                return FakeResult([])
            self.store[of_action_id] = (digest, action_id)
            return FakeResult([(of_action_id,)])
        raise AssertionError(f"unexpected statement in the ingress test: {sql[:40]}")

    def close(self) -> None:
        self.closed += 1


@dataclass
class Recorder:
    requests: list[dict[str, Any]] = field(default_factory=list)
    undos: list[dict[str, Any]] = field(default_factory=list)
    script: list[Any] = field(default_factory=list)  # Outcome or exception, consumed in order

    def answer(self, action_id: str) -> Outcome:
        item = self.script.pop(0) if self.script else Outcome(action_id, State.ACCEPTED, "allowed")
        if isinstance(item, BaseException):
            raise item
        assert isinstance(item, Outcome)
        return item


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    rec = Recorder()

    def fake_request(
        conn: object,
        erp: object,
        registry: object,
        action_type: str,
        requester: str,
        approver: str | None,
        target: str,
        params: dict[str, Any],
        reason: str | None,
        exception_id: str | None,
        *,
        org_id: str,
        **kwargs: Any,
    ) -> Outcome:
        rec.requests.append(
            {
                "conn": conn,
                "erp": erp,
                "registry": registry,
                "action_type": action_type,
                "requester": requester,
                "approver": approver,
                "target": target,
                "params": dict(params),
                "reason": reason,
                "exception_id": exception_id,
                "org_id": org_id,
                "kwargs": kwargs,
            }
        )
        return rec.answer(f"act.ct.{len(rec.requests):04d}")

    def fake_undo(
        conn: object, erp: object, registry: object, action_id: str, actor: str, **kwargs: Any
    ) -> Outcome:
        rec.undos.append(
            {
                "conn": conn,
                "erp": erp,
                "registry": registry,
                "action_id": action_id,
                "actor": actor,
                "kwargs": kwargs,
            }
        )
        return rec.answer(f"act.ct.undo{len(rec.undos)}")

    monkeypatch.setattr(service, "request", fake_request)
    monkeypatch.setattr(service, "undo", fake_undo)
    return rec


@pytest.fixture
def erp() -> FakeErp:
    return FakeErp()


@pytest.fixture
def registry() -> dict[ActionType, FakeSpec]:
    return {ActionType.HOLD_INVOICE: FakeSpec()}


@pytest.fixture
def conns() -> list[FakeConn]:
    return []


@pytest.fixture
def ledger() -> dict[str, tuple[str, str]]:
    """The ops.webhook_request table of the test database."""
    return {}


def make_client(
    recorder: Recorder,
    erp: FakeErp,
    registry: dict[ActionType, FakeSpec],
    conns: list[FakeConn],
    ledger: dict[str, tuple[str, str]],
) -> TestClient:
    def open_conn() -> FakeConn:
        conn = FakeConn(store=ledger)
        conns.append(conn)
        return conn

    app = api.create_app(
        Settings(actions_token=TOKEN),
        conn_factory=open_conn,  # type: ignore[arg-type]
        erp=erp,  # type: ignore[arg-type]
        registry=registry,  # type: ignore[arg-type]
        org_id=ORG,
    )
    return TestClient(app)


@pytest.fixture
def client(
    recorder: Recorder,
    erp: FakeErp,
    registry: dict[ActionType, FakeSpec],
    conns: list[FakeConn],
    ledger: dict[str, tuple[str, str]],
) -> Iterator[TestClient]:
    with make_client(recorder, erp, registry, conns, ledger) as test_client:
        yield test_client


def post_action(
    client: TestClient,
    action: str,
    body: dict[str, Any] | None = None,
    *,
    authorization: str | None = f"Bearer {TOKEN}",
    key: str | None = None,
    send_key: bool = True,
    content_type: str = "application/json",
    raw: bytes | None = None,
) -> Any:
    headers: dict[str, str] = {"Content-Type": content_type}
    if authorization is not None:
        headers["Authorization"] = authorization
    if send_key:
        if key is not None:
            headers["Idempotency-Key"] = key
        elif body is not None and isinstance(body.get("of_action_id"), str):
            headers["Idempotency-Key"] = body["of_action_id"]
        else:
            headers["Idempotency-Key"] = ACTION_ID
    data = raw if raw is not None else json.dumps(body if body is not None else {})
    return client.post(f"/actions/{action}", content=data, headers=headers)


def refused(reason: str) -> dict[str, str]:
    return {"status": "refused", "reason_code": reason}


# --- health and the bearer --------------------------------------------------------------------


def test_health_answers_without_a_token(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_does_not_echo_the_token(client: TestClient) -> None:
    response = client.get("/health", headers=AUTH)
    assert TOKEN not in response.text


@pytest.mark.parametrize(
    "authorization",
    [None, "", "Bearer", "Bearer ", "Bearer wrong-token", f"Basic {TOKEN}", TOKEN],
)
def test_a_missing_or_wrong_bearer_is_401_and_nothing_runs(
    client: TestClient, recorder: Recorder, authorization: str | None
) -> None:
    response = post_action(
        client, "HoldInvoice", make_body("HoldInvoice"), authorization=authorization
    )
    assert response.status_code == 401
    assert response.json() == refused("UNAUTHENTICATED")
    assert recorder.requests == []


def test_authentication_comes_before_the_action_type_check(client: TestClient) -> None:
    response = post_action(client, "DeleteEverything", {"x": 1}, authorization="Bearer nope")
    assert response.status_code == 401
    assert response.json() == refused("UNAUTHENTICATED")


def test_the_bearer_is_compared_with_hmac_compare_digest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[bytes, bytes]] = []
    real = api.hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(api.hmac, "compare_digest", spy)
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert response.status_code == 202
    assert seen


def test_the_token_is_never_echoed_or_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    wrong = post_action(
        client, "HoldInvoice", make_body("HoldInvoice"), authorization="Bearer wrong-value"
    )
    good = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    unknown = post_action(client, "DeleteEverything", {"x": 1})
    undo = client.post(
        "/actions/undo",
        json={"action_id": "act.ct.x", "actor": "ana"},
        headers={"Authorization": "Bearer wrong-value"},
    )
    for response in (wrong, good, unknown, undo):
        assert TOKEN not in response.text
        assert "wrong-value" not in response.text
    assert TOKEN not in caplog.text
    assert "wrong-value" not in caplog.text


# --- routing and the content gate -----------------------------------------------------------


def test_an_unknown_action_type_is_404_with_a_fixed_reason(
    client: TestClient, recorder: Recorder
) -> None:
    response = post_action(client, "DeleteEverything", {"x": 1})
    assert response.status_code == 404
    assert response.json() == refused("UNKNOWN_ACTION_TYPE")
    assert recorder.requests == []


def test_a_non_json_content_type_is_415(client: TestClient, recorder: Recorder) -> None:
    response = post_action(
        client, "HoldInvoice", make_body("HoldInvoice"), content_type="text/plain"
    )
    assert response.status_code == 415
    assert response.json() == refused("UNSUPPORTED_MEDIA_TYPE")
    assert recorder.requests == []


def test_json_with_a_charset_parameter_is_accepted(client: TestClient) -> None:
    response = post_action(
        client,
        "HoldInvoice",
        make_body("HoldInvoice"),
        content_type="application/json; charset=utf-8",
    )
    assert response.status_code == 202


def test_a_body_over_64_kb_is_413_and_nothing_is_parsed(
    client: TestClient, recorder: Recorder
) -> None:
    raw = b'{"x": "' + b"a" * api.MAX_BODY_BYTES + b'"}'
    response = post_action(client, "HoldInvoice", raw=raw)
    assert response.status_code == 413
    assert response.json() == refused("PAYLOAD_TOO_LARGE")
    assert recorder.requests == []


def test_a_body_of_exactly_64_kb_is_not_refused_for_its_size(client: TestClient) -> None:
    response = post_action(client, "HoldInvoice", raw=b" " * api.MAX_BODY_BYTES)
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": "body",
    }


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b'{"quantity": NaN}', b"\xff\xfe"])
def test_a_body_that_is_not_a_finite_json_object_is_422_body(
    client: TestClient, recorder: Recorder, raw: bytes
) -> None:
    response = post_action(client, "RaisePurchaseOrder", raw=raw)
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": "body",
    }
    assert recorder.requests == []


# --- field validation (422, field name only) ------------------------------------------------


@pytest.mark.parametrize(
    ("action", "overrides", "field_name"),
    [
        ("HoldInvoice", {"contract_version": 2}, "contract_version"),
        ("HoldInvoice", {"contract_version": True}, "contract_version"),
        ("HoldInvoice", {"contract_version": "1"}, "contract_version"),
        ("HoldInvoice", {"of_action_id": "bad id!"}, "of_action_id"),
        ("HoldInvoice", {"of_action_id": None}, "of_action_id"),
        ("HoldInvoice", {"action_type": "ReleaseInvoice"}, "action_type"),
        ("HoldInvoice", {"actor_id": "   "}, "actor_id"),
        ("HoldInvoice", {"actor_id": None}, "actor_id"),
        ("HoldInvoice", {"target_key": ""}, "target_key"),
        ("HoldInvoice", {"target_type": "Supplier"}, "target_type"),
        ("ApprovePurchaseOrder", {"target_type": "Invoice"}, "target_type"),
        ("RaisePurchaseOrder", {"target_type": "Invoice"}, "target_type"),
        ("HoldInvoice", {"erp_name": None}, "erp_name"),
        ("HoldInvoice", {"erp_name": "  "}, "erp_name"),
        ("RaisePurchaseOrder", {"erp_name": "ACC-1"}, "erp_name"),
        ("OpenSupplierQuery", {"erp_name": "ACC-1"}, "erp_name"),
        ("HoldInvoice", {"params": []}, "params"),
        ("HoldInvoice", {"params": None}, "params"),
    ],
)
def test_an_invalid_field_is_422_with_its_name(
    client: TestClient,
    recorder: Recorder,
    action: str,
    overrides: dict[str, Any],
    field_name: str,
) -> None:
    response = post_action(client, action, make_body(action, **overrides))
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": field_name,
    }
    assert recorder.requests == []


def _without(action: str, key: str) -> dict[str, Any]:
    params = dict(DEFAULTS[action][3])
    del params[key]
    return make_body(action, params=params)


@pytest.mark.parametrize(
    ("action", "body", "field_name"),
    [
        ("HoldInvoice", _without("HoldInvoice", "reason"), "params.reason"),
        (
            "ReleaseInvoice",
            _without("ReleaseInvoice", "second_approver_id"),
            "params.second_approver_id",
        ),
        ("RaisePurchaseOrder", make_body("RaisePurchaseOrder", params={}), "params.material_key"),
        (
            "RaisePurchaseOrder",
            make_body(
                "RaisePurchaseOrder", params={**DEFAULTS["RaisePurchaseOrder"][3], "quantity": "2"}
            ),
            "params.quantity",
        ),
        (
            "RaisePurchaseOrder",
            make_body(
                "RaisePurchaseOrder",
                params={**DEFAULTS["RaisePurchaseOrder"][3], "approver_id": None},
            ),
            "params.approver_id",
        ),
        (
            "ReleaseInvoice",
            make_body(
                "ReleaseInvoice",
                params={**DEFAULTS["ReleaseInvoice"][3], "exceptions_resolved": "yes"},
            ),
            "params.exceptions_resolved",
        ),
        ("ApprovePurchaseOrder", make_body("ApprovePurchaseOrder", params={}), "params.comment"),
        ("OpenSupplierQuery", _without("OpenSupplierQuery", "body"), "params.body"),
    ],
)
def test_an_invalid_param_is_422_with_its_dotted_name(
    client: TestClient, recorder: Recorder, action: str, body: dict[str, Any], field_name: str
) -> None:
    response = post_action(client, action, body)
    assert response.status_code == 422
    assert response.json()["field"] == field_name
    assert recorder.requests == []


@pytest.mark.parametrize(
    ("kwargs", "field_name"),
    [
        ({"send_key": False}, "Idempotency-Key"),
        ({"key": "act.fixture.other"}, "Idempotency-Key"),
    ],
)
def test_the_idempotency_key_must_equal_of_action_id(
    client: TestClient, recorder: Recorder, kwargs: dict[str, Any], field_name: str
) -> None:
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"), **kwargs)
    assert response.status_code == 422
    assert response.json()["field"] == field_name
    assert recorder.requests == []


def test_a_validation_error_never_echoes_the_submitted_value(
    client: TestClient, recorder: Recorder
) -> None:
    marker = "SENTINEL-VALUE-7731"
    bodies = [
        make_body("HoldInvoice", target_type=marker),
        make_body("HoldInvoice", contract_version=marker),
        make_body(
            "RaisePurchaseOrder", params={**DEFAULTS["RaisePurchaseOrder"][3], "quantity": marker}
        ),
    ]
    for body in bodies:
        response = post_action(client, body["action_type"], body)
        assert response.status_code == 422
        assert marker not in response.text
    assert recorder.requests == []


# --- mapping of the documented fields to the service ----------------------------------------


def test_a_valid_hold_is_passed_to_the_service_with_its_fields(
    client: TestClient, recorder: Recorder, erp: FakeErp, registry: dict[ActionType, FakeSpec]
) -> None:
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert response.status_code == 202
    assert response.json() == {"status": "accepted", "of_action_id": ACTION_ID, "duplicate": False}
    call = recorder.requests[0]
    assert call["action_type"] == "hold_invoice"
    assert call["requester"] == "ana.clerk"
    assert call["approver"] is None
    assert call["target"] == "ACC-PINV-2018-00042"
    assert call["reason"] == "Price differs from PO"
    assert call["exception_id"] is None
    assert call["params"] == {"reason": "Price differs from PO", "exception_id": None}
    assert call["org_id"] == ORG
    assert call["erp"] is erp
    assert call["registry"] is registry


def test_a_hold_carries_its_exception_id_as_the_exception(
    client: TestClient, recorder: Recorder
) -> None:
    body = make_body("HoldInvoice", params={"reason": "Late", "exception_id": "exc.bpi.3"})
    post_action(client, "HoldInvoice", body)
    assert recorder.requests[0]["exception_id"] == "exc.bpi.3"


def test_a_valid_release_maps_the_second_approver_and_the_releasing_manager(
    client: TestClient, recorder: Recorder
) -> None:
    body = make_body(
        "ReleaseInvoice",
        params={
            "override_reason": "Checked",
            "exceptions_resolved": True,
            "second_approver_id": "mo.manager2",
        },
    )
    response = post_action(client, "ReleaseInvoice", body)
    assert response.status_code == 202
    call = recorder.requests[0]
    assert call["action_type"] == "release_invoice"
    assert call["requester"] == "mia.manager"
    assert call["approver"] == "mia.manager"
    assert call["target"] == "ACC-PINV-2018-00042"
    assert call["reason"] == "Checked"
    assert call["exception_id"] is None
    assert call["params"] == {
        "override_reason": "Checked",
        "exceptions_resolved": True,
        "second_approver": "mo.manager2",
    }


def test_a_valid_raise_uses_the_supplier_key_and_names_the_approver(
    client: TestClient, recorder: Recorder
) -> None:
    response = post_action(client, "RaisePurchaseOrder", make_body("RaisePurchaseOrder"))
    assert response.status_code == 202
    call = recorder.requests[0]
    assert call["action_type"] == "raise_po"
    assert call["requester"] == "ben.buyer"
    assert call["approver"] == "alex.approver"
    assert call["target"] == "sup.bpi.9"
    assert call["reason"] is None
    assert call["exception_id"] is None
    assert call["params"] == DEFAULTS["RaisePurchaseOrder"][3]


def test_a_valid_approve_carries_the_comment_and_no_requester(
    client: TestClient, recorder: Recorder
) -> None:
    response = post_action(client, "ApprovePurchaseOrder", make_body("ApprovePurchaseOrder"))
    assert response.status_code == 202
    call = recorder.requests[0]
    assert call["action_type"] == "approve_po"
    # The contract carries no requester for an approval, so it is empty and the service refuses
    # the approval as REQUESTER_MISSING (segregation of duties fails closed).
    assert call["requester"] == ""
    assert call["approver"] == "alex.approver"
    assert call["target"] == "PO-0001"
    assert call["reason"] == "Within budget"
    assert call["params"] == {"comment": "Within budget"}


def test_a_supplier_query_takes_the_draft_approver_and_confirms_only_by_params(
    client: TestClient, recorder: Recorder
) -> None:
    body = make_body("OpenSupplierQuery", confirmed=True, scenario_ts="2026-01-01")
    response = post_action(client, "OpenSupplierQuery", body)
    assert response.status_code == 202
    call = recorder.requests[0]
    assert call["action_type"] == "supplier_query"
    assert call["requester"] == "ben.buyer"
    # The authority-checked approver of the draft is the person named in draft_approved_by.
    assert call["approver"] == "mia.manager"
    assert call["target"] == "sup.bpi.9"
    assert call["kwargs"].get("confirmed", False) is False
    assert call["kwargs"].get("scenario_ts") is None


def test_params_confirm_send_true_confirms_the_supplier_query(
    client: TestClient, recorder: Recorder
) -> None:
    params = dict(DEFAULTS["OpenSupplierQuery"][3], confirmSend=True)
    response = post_action(
        client, "OpenSupplierQuery", make_body("OpenSupplierQuery", params=params)
    )
    assert response.status_code == 202
    assert recorder.requests[0]["kwargs"]["confirmed"] is True


def test_a_confirm_send_that_is_not_a_boolean_is_422(
    client: TestClient, recorder: Recorder
) -> None:
    params = dict(DEFAULTS["OpenSupplierQuery"][3], confirmSend="yes")
    response = post_action(
        client, "OpenSupplierQuery", make_body("OpenSupplierQuery", params=params)
    )
    assert response.status_code == 422
    assert response.json()["field"] == "params.confirmSend"
    assert recorder.requests == []


def test_fields_outside_the_contract_are_not_passed_on(
    client: TestClient, recorder: Recorder
) -> None:
    body = make_body(
        "HoldInvoice", params={"reason": "r", "exception_id": None, "secret": "x", "items": [1]}
    )
    post_action(client, "HoldInvoice", body)
    assert recorder.requests[0]["params"] == {"reason": "r", "exception_id": None}


# --- outcomes -------------------------------------------------------------------------------


def test_a_business_refusal_is_409_with_the_reason_code_only(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.script.append(Outcome("act.ct.0001", State.REFUSED, "VALUE_LIMIT", "aud.ct.1"))
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert response.status_code == 409
    assert response.json() == refused("VALUE_LIMIT")


def test_an_erp_outage_at_pre_check_is_503_so_open_foundry_retries(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.script.append(Outcome("act.ct.0001", State.REFUSED, "ERP_UNAVAILABLE"))
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert response.status_code == 503
    assert response.json() == {"status": "error", "reason_code": "ERP_UNAVAILABLE"}


def test_the_same_id_and_body_again_is_a_duplicate_with_the_stored_action_and_runs_once(
    client: TestClient, recorder: Recorder
) -> None:
    body = make_body("HoldInvoice")
    assert post_action(client, "HoldInvoice", body).status_code == 202
    second = post_action(client, "HoldInvoice", body)
    assert second.status_code == 200
    assert second.json() == {
        "status": "accepted",
        "of_action_id": ACTION_ID,
        "duplicate": True,
        "action_id": "act.ct.0001",
    }
    assert len(recorder.requests) == 1


def test_the_webhook_row_is_written_in_the_action_transaction_with_the_body_digest(
    client: TestClient, conns: list[FakeConn], ledger: dict[str, tuple[str, str]]
) -> None:
    body = make_body("HoldInvoice")
    assert post_action(client, "HoldInvoice", body).status_code == 202
    digest = hashlib.sha256(json.dumps(body).encode("utf-8")).hexdigest()
    assert ledger == {ACTION_ID: (digest, "act.ct.0001")}
    first = conns[0]
    assert "pg_advisory_xact_lock" in first.statements[0]
    assert any(sql.startswith("INSERT INTO ops.webhook_request") for sql in first.statements)
    assert first.commits == 1


def test_the_idempotency_memory_is_the_table_not_the_process(
    recorder: Recorder,
    erp: FakeErp,
    registry: dict[ActionType, FakeSpec],
    conns: list[FakeConn],
    ledger: dict[str, tuple[str, str]],
) -> None:
    body = make_body("HoldInvoice")
    with make_client(recorder, erp, registry, conns, ledger) as first:
        assert post_action(first, "HoldInvoice", body).status_code == 202
    with make_client(recorder, erp, registry, conns, ledger) as restarted:
        again = post_action(restarted, "HoldInvoice", body)
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert len(recorder.requests) == 1


def test_the_same_id_with_another_body_is_id_reused(client: TestClient, recorder: Recorder) -> None:
    assert post_action(client, "HoldInvoice", make_body("HoldInvoice")).status_code == 202
    other = make_body("HoldInvoice", params={"reason": "Different", "exception_id": None})
    response = post_action(client, "HoldInvoice", other)
    assert response.status_code == 409
    assert response.json() == refused("ID_REUSED")
    assert len(recorder.requests) == 1


def test_a_refused_id_writes_no_webhook_row_so_a_retry_is_decided_again(
    client: TestClient, recorder: Recorder, ledger: dict[str, tuple[str, str]]
) -> None:
    recorder.script.append(Outcome("act.ct.0001", State.REFUSED, "VALUE_LIMIT"))
    body = make_body("HoldInvoice")
    assert post_action(client, "HoldInvoice", body).status_code == 409
    assert ledger == {}
    assert post_action(client, "HoldInvoice", body).status_code == 202
    assert len(recorder.requests) == 2
    third = post_action(client, "HoldInvoice", body)
    assert third.status_code == 200
    assert third.json()["duplicate"] is True
    assert len(recorder.requests) == 2


def test_the_connection_is_closed_after_a_request(
    client: TestClient, conns: list[FakeConn]
) -> None:
    post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert len(conns) == 1
    assert conns[0].closed == 1


def test_an_unexpected_error_is_a_generic_500_with_a_correlation_id(
    client: TestClient,
    recorder: Recorder,
    conns: list[FakeConn],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder.script.append(RuntimeError("SELECT secret FROM ops.outbox sentinel-db-text"))
    response = post_action(client, "HoldInvoice", make_body("HoldInvoice"))
    assert response.status_code == 500
    body = response.json()
    assert body["status"] == "error"
    assert body["reason_code"] == "INTERNAL_ERROR"
    assert HEX32.fullmatch(body["correlation_id"])
    assert "sentinel-db-text" not in response.text
    assert "SELECT" not in response.text
    assert "sentinel-db-text" not in caplog.text
    assert body["correlation_id"] in caplog.text
    assert conns[0].closed == 1


# --- undo -----------------------------------------------------------------------------------

UNDO_BODY = {"action_id": "act.ct.hold1", "actor": "ana.clerk"}


def test_an_undo_is_accepted_and_runs_the_service_undo(
    client: TestClient, recorder: Recorder, erp: FakeErp
) -> None:
    response = client.post("/actions/undo", json=UNDO_BODY, headers=AUTH)
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "accepted"
    assert body["state"] == "ACCEPTED"
    assert body["action_id"].startswith("act.ct.")
    call = recorder.undos[0]
    assert call["action_id"] == "act.ct.hold1"
    assert call["actor"] == "ana.clerk"
    assert call["erp"] is erp
    assert call["kwargs"] == {}


def test_a_refused_undo_is_409_with_state_reason_and_audit(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.script.append(Outcome("act.ct.undo9", State.REFUSED, "NO_UNDO", "aud.ct.9"))
    response = client.post("/actions/undo", json=UNDO_BODY, headers=AUTH)
    assert response.status_code == 409
    assert response.json() == {
        "status": "refused",
        "action_id": "act.ct.undo9",
        "state": "REFUSED",
        "reason_code": "NO_UNDO",
        "audit_id": "aud.ct.9",
    }


def test_an_undo_of_an_unknown_action_is_404_without_its_text(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.script.append(LookupError("no action act.ct.sentinel-id"))
    response = client.post("/actions/undo", json=UNDO_BODY, headers=AUTH)
    assert response.status_code == 404
    assert response.json() == refused("ACTION_NOT_FOUND")
    assert "sentinel-id" not in response.text


def test_an_undo_of_an_action_in_the_wrong_state_is_409(
    client: TestClient, recorder: Recorder
) -> None:
    recorder.script.append(ActionStateError("only an EXECUTED action can be undone"))
    response = client.post("/actions/undo", json=UNDO_BODY, headers=AUTH)
    assert response.status_code == 409
    assert response.json() == refused("ACTION_NOT_UNDOABLE")


def test_an_undo_needs_the_bearer(client: TestClient, recorder: Recorder) -> None:
    response = client.post("/actions/undo", json=UNDO_BODY)
    assert response.status_code == 401
    assert response.json() == refused("UNAUTHENTICATED")
    assert recorder.undos == []


@pytest.mark.parametrize(
    ("body", "field_name"),
    [
        ({"action_id": "hold-1", "actor": "ana.clerk"}, "action_id"),
        ({"action_id": "act.ct." + "x" * 200, "actor": "ana.clerk"}, "action_id"),
        ({"action_id": "act.ct.hold1", "actor": "   "}, "actor"),
        ({"action_id": "act.ct.hold1"}, "actor"),
    ],
)
def test_an_invalid_undo_body_is_422_with_the_field_name(
    client: TestClient, recorder: Recorder, body: dict[str, Any], field_name: str
) -> None:
    response = client.post("/actions/undo", json=body, headers=AUTH)
    assert response.status_code == 422
    assert response.json()["field"] == field_name
    assert recorder.undos == []


# --- surface and configuration --------------------------------------------------------------


def test_the_worker_is_not_exposed_and_no_docs_are_served(client: TestClient) -> None:
    paths = {getattr(route, "path", "") for route in client.app.routes}  # type: ignore[attr-defined]
    assert "/worker/run" not in paths
    assert client.post("/worker/run", headers=AUTH).status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_create_app_refuses_to_start_without_a_token(
    erp: FakeErp, registry: dict[ActionType, FakeSpec]
) -> None:
    with pytest.raises(ConfigError, match="ACTIONS_TOKEN"):
        api.create_app(
            Settings(actions_token=""),
            conn_factory=FakeConn,  # type: ignore[arg-type]
            erp=erp,  # type: ignore[arg-type]
            registry=registry,  # type: ignore[arg-type]
            org_id=ORG,
        )


def test_create_app_refuses_to_start_without_an_organisation(
    erp: FakeErp, registry: dict[ActionType, FakeSpec]
) -> None:
    with pytest.raises(ConfigError, match="CT_ORG_IDS"):
        api.create_app(
            Settings(actions_token=TOKEN),
            conn_factory=FakeConn,  # type: ignore[arg-type]
            erp=erp,  # type: ignore[arg-type]
            registry=registry,  # type: ignore[arg-type]
            org_id="",
        )


def test_the_organisation_is_the_first_entry_of_ct_org_ids() -> None:
    assert api._first_org(" org.ct.a , org.ct.b") == "org.ct.a"
    with pytest.raises(ConfigError, match="CT_ORG_IDS"):
        api._first_org(" , ")


def test_main_needs_ct_org_ids_and_names_only_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CT_ORG_IDS", raising=False)
    with pytest.raises(ConfigError, match="CT_ORG_IDS"):
        api.main()
