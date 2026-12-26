"""Exception detail (the drawer): rule, features, evidence, timeline, recommended, actions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app

EXC = "exc.bpi.2000000017_00001.0115"
EXC_MARK = "FROM ont.exception e LEFT JOIN ops.exception_detail d"
EVENTS_MARK = "FROM ops.exception_event WHERE exception_id"
ACTIONS_MARK = "FROM ont.action a WHERE a.exception_id"
ERP_MARK = "FROM ont.external_id WHERE system = 'erpnext'"
INV = "inv.bpi.2000000017_00001.0115"
T1 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 11, 3, 9, 30, tzinfo=UTC)


def _exception(
    *,
    action: str | None = "HoldInvoice",
    target: str | None = INV,
    invoice: str | None = INV,
) -> tuple[Any, ...]:
    return (
        EXC,
        "R1",
        "R1-1+dd07cab6",
        "OPEN",
        "HIGH",
        "inv.bpi.2000000017_00001",
        Decimal("815.00"),
        invoice,
        "poi.bpi.2000000017_00001",
        "po.bpi.companyID_0000.2000000017",
        "sup.bpi.vendorID_0003",
        "ana.clerk",
        None,
        None,
        "checked by phone",
        "Invoice price differs from the PO",
        {"price_delta": 0.1},
        {"price": "observed"},
        {"po_price": 100, "inv_price": 110},
        False,
        action,
        target,
    )


def _client(
    exception_rows: list[tuple[Any, ...]] | None = None,
    events: list[tuple[Any, ...]] | None = None,
    actions: list[tuple[Any, ...]] | None = None,
    erp: list[tuple[Any, ...]] | None = None,
) -> tuple[TestClient, FakeConn]:
    answers: dict[str, Any] = {
        EXC_MARK: [[_exception()] if exception_rows is None else exception_rows],
        EVENTS_MARK: [events or []],
        ACTIONS_MARK: [actions or []],
        ERP_MARK: [erp or []],
    }
    conn = FakeConn(answers)
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    return client, conn


def test_the_detail_needs_a_session() -> None:
    conn = FakeConn({})
    client = TestClient(create_app(make_settings(), pool=FakePool(conn)))
    assert client.get(f"/api/exceptions/{EXC}").status_code == 401


def test_an_unknown_exception_is_not_found() -> None:
    client, _ = _client(exception_rows=[])
    response = client.get(f"/api/exceptions/{EXC}")
    assert response.status_code == 404
    assert response.json() == {"reason_code": "EXCEPTION_NOT_FOUND"}


def test_a_bad_id_is_refused_by_field() -> None:
    client, _ = _client()
    response = client.get("/api/exceptions/not-an-exception")
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "id"}


def test_the_detail_has_the_contract_shape() -> None:
    client, _ = _client(
        events=[(T1, "OPENED", "OPEN", "HIGH")],
        actions=[("act.ct.one", "HOLD_INVOICE", "EXECUTED", "ana.clerk", T2)],
        erp=[("ACC-PINV-2018-00042",)],
    )
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert set(body) == {
        "exception",
        "rule",
        "features",
        "feature_classes",
        "evidence",
        "relies_on_synthetic",
        "timeline",
        "recommended",
        "actions",
    }
    exc = body["exception"]
    assert exc["id"] == EXC
    assert exc["value_at_risk_eur"] == "815.00"
    assert exc["owner"] == "ana.clerk"
    assert exc["note"] == "checked by phone"
    assert body["rule"] == {
        "id": "R1",
        "version": "R1-1+dd07cab6",
        "reason": "Invoice price differs from the PO",
    }
    assert body["features"] == {"price_delta": 0.1}
    assert body["feature_classes"] == {"price": "observed"}
    assert body["evidence"] == {"po_price": 100, "inv_price": 110}
    assert body["relies_on_synthetic"] is False
    assert body["actions"] == [
        {
            "id": "act.ct.one",
            "type": "HOLD_INVOICE",
            "state": "EXECUTED",
            "requester": "ana.clerk",
            "at": "2026-11-03T09:30:00Z",
        }
    ]


def test_the_timeline_merges_logic_events_and_actions_in_time_order() -> None:
    client, _ = _client(
        events=[(T1, "OPENED", "OPEN", "HIGH"), (T2, "UPDATED", "ASSIGNED", "HIGH")],
        actions=[("act.ct.one", "HOLD_INVOICE", "EXECUTED", "ana.clerk", T2)],
        erp=[("ACC-PINV-2018-00042",)],
    )
    timeline = client.get(f"/api/exceptions/{EXC}").json()["timeline"]
    assert [item["at"] for item in timeline] == [
        "2026-11-02T09:00:00Z",
        "2026-11-03T09:30:00Z",
        "2026-11-03T09:30:00Z",
    ]
    assert timeline[0] == {
        "at": "2026-11-02T09:00:00Z",
        "kind": "OPENED",
        "label": "Opened: severity HIGH, status OPEN",
        "source": "logic",
    }
    assert timeline[2]["source"] == "action"
    assert timeline[2]["kind"] == "ACTION"
    assert timeline[2]["label"] == "HOLD_INVOICE EXECUTED"


def test_a_hold_recommendation_resolves_its_erp_name() -> None:
    client, conn = _client(erp=[("ACC-PINV-2018-00042",)])
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert body["recommended"] == {
        "action": "HoldInvoice",
        "target_type": "Invoice",
        "target_key": INV,
        "erp_name": "ACC-PINV-2018-00042",
    }
    erp_calls = [params for sql, params in conn.calls if ERP_MARK in sql]
    assert erp_calls == [{"key": INV, "type": "Purchase Invoice"}]


def test_a_recommendation_without_an_erp_row_has_a_null_name() -> None:
    client, _ = _client(erp=[])
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert body["recommended"]["erp_name"] is None
    assert body["recommended"]["target_type"] == "Invoice"


def test_a_supplier_query_recommendation_has_no_erp_lookup() -> None:
    supplier_target = "sup.bpi.vendorID_0003"
    client, conn = _client(
        exception_rows=[
            _exception(action="OpenSupplierQuery", target=supplier_target, invoice=None)
        ]
    )
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert body["recommended"] == {
        "action": "OpenSupplierQuery",
        "target_type": "Supplier",
        "target_key": supplier_target,
        "erp_name": None,
    }
    assert not [sql for sql, _ in conn.calls if ERP_MARK in sql]


def test_no_recommendation_gives_nulls() -> None:
    client, conn = _client(exception_rows=[_exception(action=None, target=None)])
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert body["recommended"] == {
        "action": None,
        "target_type": None,
        "target_key": None,
        "erp_name": None,
    }
    assert not [sql for sql, _ in conn.calls if ERP_MARK in sql]


def test_the_actions_query_takes_the_exception_and_its_invoice_newest_first() -> None:
    client, conn = _client()
    client.get(f"/api/exceptions/{EXC}")
    sql, params = next((sql, params) for sql, params in conn.calls if ACTIONS_MARK in sql)
    assert "a.invoice_id = %(inv)s" in sql
    assert "ORDER BY a._loaded_at DESC" in sql
    assert params == {"exc": EXC, "inv": INV}


def test_a_missing_detail_row_gives_empty_rule_fields() -> None:
    row = (
        EXC,
        "R1",
        "R1-1+x",
        "OPEN",
        "LOW",
        "k",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    client, _ = _client(exception_rows=[row])
    body = client.get(f"/api/exceptions/{EXC}").json()
    assert body["rule"]["reason"] is None
    assert body["features"] == {}
    assert body["feature_classes"] == {}
    assert body["evidence"] == {}
    assert body["relies_on_synthetic"] is False
