"""The pre-check endpoint `POST /actions/{Type}/precheck` (PHASE_6_PLAN W5, task 6.1).

The endpoint runs the same authority check and the catalogue pre-check as a webhook would, with a
fresh ERPNext read, and answers `{"ok", "reason_code", "message"}`. It writes nothing: the spy
connection below fails the test on any statement but the authority read. The ERPNext side is
FakeErp and FakeSpec; the live test runs against the scratch database and is skipped without
CT_ACTIONS_SCRATCH=1.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from doubles import FakeErp, FakeSpec, default_precheck
from fastapi.testclient import TestClient
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions import api
from ct_actions.authority import ActionType
from ct_actions.config import Settings
from ct_actions.db import connect_actions
from ct_actions.ports import ErpTimeout, PreCheck

TOKEN = "sentinel-actions-token-precheck-6-1"  # noqa: S105 (a test double, not a credential)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
AUTHORITY_SELECT = "SELECT user_code, roles, limit_eur, enabled FROM ops.action_authority"

AUTHORITY_ROWS: list[tuple[str, list[str], Decimal, bool]] = [
    ("ana.clerk", ["AP_CLERK"], Decimal("5000"), True),
    ("mia.manager", ["AP_MANAGER"], Decimal("25000"), True),
    ("mo.manager2", ["AP_MANAGER"], Decimal("25000"), True),
    ("ben.buyer", ["BUYER"], Decimal("20000"), True),
    ("alex.approver", ["APPROVER"], Decimal("50000"), True),
    ("sam.approver", ["APPROVER"], Decimal("1000"), True),
]


def _body(action: str, **overrides: Any) -> dict[str, Any]:
    """A well-formed webhook body (docs/API.md), without of_action_id unless given."""
    targets: dict[str, tuple[str, str | None, str, dict[str, Any]]] = {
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
            {"override_reason": "Checked", "exceptions_resolved": True, "second_approver_id": None},
        ),
        "OpenSupplierQuery": (
            "Supplier",
            None,
            "sup.bpi.9",
            {
                "subject": "Missing note",
                "body": "Please send it",
                "draft_approved_by": "mia.manager",
            },
        ),
        "ApprovePurchaseOrder": ("PurchaseOrder", "PO-0001", "po.bpi.1", {"comment": "OK"}),
    }
    actors = {
        "HoldInvoice": "ana.clerk",
        "ReleaseInvoice": "mia.manager",
        "OpenSupplierQuery": "ben.buyer",
        "ApprovePurchaseOrder": "alex.approver",
    }
    target_type, erp_name, target_key, params = targets[action]
    body: dict[str, Any] = {
        "contract_version": 1,
        "action_type": action,
        "actor_id": actors[action],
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

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None


class SpyConn:
    """Stands in for the connection. Only the authority read is allowed; any other statement is a
    write or an unexpected read and fails the test where it is made."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.closed = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.statements.append(sql)
        if sql.startswith(AUTHORITY_SELECT):
            return FakeResult(list(AUTHORITY_ROWS))
        raise AssertionError(f"the pre-check ran a statement it must not: {sql[:50]}")

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def spy_conns() -> list[SpyConn]:
    return []


@pytest.fixture
def erp() -> FakeErp:
    return FakeErp()


def _client(
    erp: FakeErp,
    spies: list[SpyConn],
    registry: dict[ActionType, FakeSpec],
) -> TestClient:
    def open_conn() -> SpyConn:
        conn = SpyConn()
        spies.append(conn)
        return conn

    app = api.create_app(
        Settings(actions_token=TOKEN),
        conn_factory=open_conn,  # type: ignore[arg-type]
        erp=erp,
        registry=registry,
        org_id=ORG_ID,
    )
    return TestClient(app)


@pytest.fixture
def hold_registry() -> dict[ActionType, FakeSpec]:
    return {ActionType.HOLD_INVOICE: FakeSpec()}


@pytest.fixture
def client(
    erp: FakeErp, spy_conns: list[SpyConn], hold_registry: dict[ActionType, FakeSpec]
) -> TestClient:
    return _client(erp, spy_conns, hold_registry)


def _post(client: TestClient, action: str, body: object, *, auth: bool = True) -> Any:
    headers = dict(AUTH) if auth else {}
    return client.post(f"/actions/{action}/precheck", json=body, headers=headers)


# --- the answer ---


def test_a_passing_precheck_answers_ok_and_writes_nothing(
    client: TestClient, spy_conns: list[SpyConn], hold_registry: dict[ActionType, FakeSpec]
) -> None:
    response = _post(client, "HoldInvoice", _body("HoldInvoice"))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "reason_code": "allowed", "message": "Pre-check passed"}
    assert hold_registry[ActionType.HOLD_INVOICE].calls == ["precheck"]
    assert spy_conns[0].closed == 1
    assert all(sql.startswith(AUTHORITY_SELECT) for sql in spy_conns[0].statements)


def test_a_failing_catalogue_precheck_answers_its_fixed_code_and_the_reason(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    refused = PreCheck(ok=False, reason_code="ALREADY_HELD", modified="m1", before={})
    registry = {ActionType.HOLD_INVOICE: FakeSpec(precheck_result=refused)}
    response = _post(_client(erp, spy_conns, registry), "HoldInvoice", _body("HoldInvoice"))
    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "reason_code": "ALREADY_HELD",
        "message": "Pre-check refused: ALREADY_HELD",
    }


def test_an_authority_refusal_comes_before_the_catalogue_and_names_the_role(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    body = _body("HoldInvoice", actor_id="sam.approver")
    spec = FakeSpec()
    response = _post(_client(erp, spy_conns, {ActionType.HOLD_INVOICE: spec}), "HoldInvoice", body)
    assert response.json() == {
        "ok": False,
        "reason_code": "role_missing",
        "message": "Pre-check refused: role_missing",
    }
    assert spec.calls == ["precheck"]  # the catalogue is still asked for its pre-check first


def test_an_erp_outage_is_refused_as_erp_unavailable_not_as_an_error(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    spec = FakeSpec(precheck_error=ErpTimeout("ERP_TIMEOUT"))
    response = _post(
        _client(erp, spy_conns, {ActionType.HOLD_INVOICE: spec}),
        "HoldInvoice",
        _body("HoldInvoice"),
    )
    assert response.status_code == 200
    assert response.json()["reason_code"] == "ERP_UNAVAILABLE"
    assert response.json()["ok"] is False


def test_a_release_above_the_threshold_needs_a_second_approver(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    big = replace(default_precheck(), total_eur=Decimal("12000"))
    registry = {
        ActionType.RELEASE_INVOICE: FakeSpec(ActionType.RELEASE_INVOICE, precheck_result=big)
    }
    response = _post(_client(erp, spy_conns, registry), "ReleaseInvoice", _body("ReleaseInvoice"))
    assert response.json()["reason_code"] == "second_approver_missing"

    with_second = _body(
        "ReleaseInvoice",
        params={
            "override_reason": "Checked",
            "exceptions_resolved": True,
            "second_approver_id": "mo.manager2",
        },
    )
    ok = _post(_client(erp, spy_conns, registry), "ReleaseInvoice", with_second)
    assert ok.json() == {"ok": True, "reason_code": "allowed", "message": "Pre-check passed"}


def test_an_approval_by_the_person_who_raised_the_po_is_refused_from_the_erp_record(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    raised_by_them = PreCheck(
        ok=True,
        reason_code="OK",
        modified="m1",
        total_eur=Decimal("100"),
        before={"requester": "alex.approver"},
    )
    registry = {
        ActionType.APPROVE_PO: FakeSpec(ActionType.APPROVE_PO, precheck_result=raised_by_them)
    }
    response = _post(
        _client(erp, spy_conns, registry), "ApprovePurchaseOrder", _body("ApprovePurchaseOrder")
    )
    assert response.json()["reason_code"] == "requester_approves_own"


def test_a_supplier_query_without_the_explicit_send_is_refused_until_confirmed(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    registry = {
        ActionType.SUPPLIER_QUERY: FakeSpec(ActionType.SUPPLIER_QUERY, requires_confirmation=True)
    }
    unconfirmed = _post(
        _client(erp, spy_conns, registry), "OpenSupplierQuery", _body("OpenSupplierQuery")
    )
    assert unconfirmed.json()["reason_code"] == "CONFIRMATION_REQUIRED"
    params = dict(_body("OpenSupplierQuery")["params"], confirmSend=True)
    confirmed = _post(
        _client(erp, spy_conns, registry),
        "OpenSupplierQuery",
        _body("OpenSupplierQuery", params=params),
    )
    assert confirmed.json()["ok"] is True


# --- the request ----------------------------------------------------------------------------------


def test_the_precheck_needs_the_bearer(client: TestClient, spy_conns: list[SpyConn]) -> None:
    response = _post(client, "HoldInvoice", _body("HoldInvoice"), auth=False)
    assert response.status_code == 401
    assert response.json() == {"status": "refused", "reason_code": "UNAUTHENTICATED"}
    assert spy_conns == []


def test_an_unknown_action_type_is_404_and_opens_no_connection(
    client: TestClient, spy_conns: list[SpyConn]
) -> None:
    response = _post(client, "DeleteEverything", {"x": 1})
    assert response.status_code == 404
    assert response.json()["reason_code"] == "UNKNOWN_ACTION_TYPE"
    assert spy_conns == []


@pytest.mark.parametrize(
    ("overrides", "field_name"),
    [
        ({"contract_version": 2}, "contract_version"),
        ({"actor_id": " "}, "actor_id"),
        ({"target_key": ""}, "target_key"),
        ({"erp_name": None}, "erp_name"),
        ({"params": []}, "params"),
        ({"of_action_id": "bad id!"}, "of_action_id"),
        ({"of_action_id": None}, "of_action_id"),
    ],
)
def test_an_invalid_body_is_422_with_the_field_name(
    client: TestClient, spy_conns: list[SpyConn], overrides: dict[str, Any], field_name: str
) -> None:
    response = _post(client, "HoldInvoice", _body("HoldInvoice", **overrides))
    assert response.status_code == 422
    assert response.json() == {
        "status": "refused",
        "reason_code": "INVALID_REQUEST",
        "field": field_name,
    }
    assert spy_conns == []


def test_the_of_action_id_is_optional_but_checked_when_given(
    client: TestClient, spy_conns: list[SpyConn]
) -> None:
    absent = _post(client, "HoldInvoice", _body("HoldInvoice"))
    assert absent.status_code == 200
    given = _post(client, "HoldInvoice", _body("HoldInvoice", of_action_id="act.fixture.p1"))
    assert given.status_code == 200
    assert len(spy_conns) == 2


def test_a_body_that_is_not_an_object_is_422(client: TestClient) -> None:
    response = client.post(
        "/actions/HoldInvoice/precheck",
        content=b"[]",
        headers={**AUTH, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["field"] == "body"


def test_the_erp_content_is_not_in_the_answer(erp: FakeErp, spy_conns: list[SpyConn]) -> None:
    marker = "SENTINEL-ERP-BODY-9921"
    leaky = PreCheck(ok=False, reason_code="ALREADY_HELD", modified="m1", before={"note": marker})
    registry = {ActionType.HOLD_INVOICE: FakeSpec(precheck_result=leaky)}
    response = _post(_client(erp, spy_conns, registry), "HoldInvoice", _body("HoldInvoice"))
    assert marker not in response.text


# --- live: nothing is written to the scratch database ---


@LIVE
def test_a_live_precheck_writes_no_row_to_the_scratch_database(live_settings: Settings) -> None:
    settings = replace(live_settings, actions_token=TOKEN)

    def count_rows() -> dict[str, int]:
        conn: psycopg.Connection[tuple[object, ...]] = connect_actions(settings)
        try:
            tables = ("ont.action", "ops.outbox", "ops.webhook_request", "ont.audit_record")
            counts: dict[str, int] = {}
            for table in tables:
                row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608 (fixed names)
                conn.commit()
                assert row is not None
                counts[table] = int(str(row[0]))
            return counts
        finally:
            conn.close()

    before = count_rows()
    app = api.create_app(
        settings,
        conn_factory=lambda: connect_actions(settings),
        erp=FakeErp(),
        registry={ActionType.HOLD_INVOICE: FakeSpec()},
        org_id=ORG_ID,
    )
    with TestClient(app) as client:
        response = client.post(
            "/actions/HoldInvoice/precheck", json=_body("HoldInvoice"), headers=AUTH
        )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert count_rows() == before


def test_a_release_whose_second_approver_is_the_actor_is_refused_at_the_pre_check(
    erp: FakeErp, spy_conns: list[SpyConn]
) -> None:
    # The webhook and the pre-check share one verdict (service.decide): the same person cannot
    # both release and second an invoice above the threshold. Finding 1 keeps the browser from
    # naming the second approver at all; this pins the rule for every server-side caller.
    big = replace(default_precheck(), total_eur=Decimal("12000"))
    registry = {
        ActionType.RELEASE_INVOICE: FakeSpec(ActionType.RELEASE_INVOICE, precheck_result=big)
    }
    body = _body(
        "ReleaseInvoice",
        params={
            "override_reason": "Checked",
            "exceptions_resolved": True,
            "second_approver_id": "mia.manager",
        },
    )
    response = _post(_client(erp, spy_conns, registry), "ReleaseInvoice", body)
    assert response.json()["ok"] is False
    assert response.json()["reason_code"] == "second_approver_same_person"
