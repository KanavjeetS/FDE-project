"""Live checks against the dev database (read only). Gated by CT_WEBAPI_LIVE=1; the settings
come from the environment (WEBAPI_*, PG_*, ACTIONS_*). Nothing here writes: the pool runs as
role ct_web with default_transaction_read_only on, and the one action call is a pre-check,
which writes nothing."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from webapi_support import LoopbackClient as TestClient

from ct_webapi import db
from ct_webapi.app import create_app
from ct_webapi.audit_chain import check_chain
from ct_webapi.config import Settings

pytestmark = pytest.mark.skipif(
    os.environ.get("CT_WEBAPI_LIVE") != "1",
    reason="set CT_WEBAPI_LIVE=1 to run against the dev database",
)


@pytest.fixture(scope="module")
def live() -> Iterator[TestClient]:
    settings = Settings.from_env()
    client = TestClient(create_app(settings))
    with client:
        response = client.post("/api/session", json={"user_code": "mia.manager"})
        assert response.status_code == 200, response.json()
        client.headers["X-CT-CSRF"] = response.json()["csrf"]
        yield client


def _pool(client: TestClient) -> Any:
    return client.app.state.pool  # type: ignore[attr-defined]


def _scalar(client: TestClient, sql: str) -> Any:
    with _pool(client).connection() as conn:
        row = conn.execute(sql).fetchone()
    assert row is not None
    return row[0]


def test_the_pool_runs_as_the_read_only_role() -> None:
    settings = Settings.from_env()
    pool = db.make_pool(settings)
    pool.open()
    try:
        with pool.connection() as conn:
            assert conn.execute("SELECT current_user").fetchone() == ("ct_web",)
            assert conn.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
            assert conn.execute("SHOW statement_timeout").fetchone() == ("5s",)
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("CREATE TABLE ct_webapi_live_probe (x int)")
    finally:
        pool.close()


def test_the_audit_chain_verifies_on_the_dev_database(live: TestClient) -> None:
    with _pool(live).connection() as conn:
        result = check_chain(conn)
    assert result.ok, f"chain broken at row {result.first_bad}"


def test_the_inbox_first_page_has_groups(live: TestClient) -> None:
    body = live.get("/api/inbox?limit=50").json()
    assert body["groups"], "the inbox is empty on the dev database"
    assert len(body["groups"]) <= 50
    assert body["total_groups"] >= len(body["groups"])


def test_the_inbox_pages_by_cursor(live: TestClient) -> None:
    first = live.get("/api/inbox?limit=20").json()
    assert first["next_cursor"] is not None
    second = live.get(f"/api/inbox?limit=20&cursor={first['next_cursor']}").json()
    seen = {g["po_id"] for g in first["groups"]}
    assert not seen & {g["po_id"] for g in second["groups"]}


def test_a_supplier_page_loads(live: TestClient) -> None:
    supplier_id = _scalar(live, "SELECT id FROM ont.supplier ORDER BY id LIMIT 1")
    body = live.get(f"/api/suppliers/{supplier_id}").json()
    assert body["supplier"]["id"] == supplier_id
    assert "legal_entity" in body


def test_a_purchase_order_page_loads_with_a_match_grid(live: TestClient) -> None:
    po_id = _scalar(
        live,
        "SELECT po.id FROM ont.purchase_order po"
        " JOIN ont.po_item pi ON pi.purchase_order_id = po.id"
        " ORDER BY po.id LIMIT 1",
    )
    body = live.get(f"/api/purchase-orders/{po_id}").json()
    assert body["po"]["id"] == po_id
    assert body["match"], "an order with items has a match grid"
    assert body["process"]["reference"], "the flow has a reference process"


def test_an_exception_detail_loads(live: TestClient) -> None:
    exc_id = _scalar(
        live, "SELECT id FROM ont.exception WHERE status <> 'RESOLVED' ORDER BY id LIMIT 1"
    )
    body = live.get(f"/api/exceptions/{exc_id}").json()
    assert body["exception"]["id"] == exc_id


def test_the_admin_clock_and_rules_load(live: TestClient) -> None:
    clock = live.get("/api/admin/clock").json()
    assert clock["clock"] is not None
    rules = live.get("/api/admin/rules").json()
    assert rules["rules"], "the last logic runs carry rule versions"


def test_a_precheck_writes_nothing_and_answers(live: TestClient) -> None:
    invoice_id = _scalar(
        live,
        "SELECT i.id FROM ont.invoice i JOIN ont.external_id x ON x.object_key = i.id"
        " WHERE x.system = 'erpnext' AND x.external_type = 'Purchase Invoice' LIMIT 1",
    )
    response = live.post(
        "/api/actions/precheck",
        json={
            "action_type": "HoldInvoice",
            "target_key": invoice_id,
            "params": {"reason": "live check"},
        },
    )
    assert response.status_code == 200, response.json()
    assert set(response.json()) == {"ok", "reason_code", "message"}
