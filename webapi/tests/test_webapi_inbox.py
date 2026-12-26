"""Inbox: the grouped page (keyset on group_priority, po_id; never OFFSET), its filters and cursor
the exceptions of one group. Route SQL is checked by its markers; the live tests run it on the DB.

Plan 6.3: the keyset predicate follows the index ops.inbox_po_rank_idx (group_priority DESC, po_id).
EXPLAIN of the page query is in the live test comment, not in code.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app
from ct_webapi.routes import inbox

PO = "po.bpi.companyID_0000.2000000005"
CLOCK_AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
OLDEST = datetime(2026, 11, 1, tzinfo=UTC)
PAGE_MARK = "WITH page AS"
COUNT_MARK = "SELECT count(*) FROM ops.inbox_po g"
CLOCK_MARK = "FROM ops.clock WHERE id = 'main'"
GROUP_MARK = "ORDER BY d.priority DESC, e.id"


def _row(
    po: str = PO,
    *,
    rank: int = 3,
    priority: str = "12.3400",
    supplier: str | None = "sup.bpi.vendorID_0003",
    band: str | None = "RED",
    owners: list[str] | None = None,
) -> tuple[Any, ...]:
    return (
        po,
        3,
        rank,
        Decimal("1234.5"),
        Decimal(priority),
        ["R1", "R3"],
        OLDEST,
        supplier,
        None if supplier is None else "Acme GmbH",
        band,
        owners,
    )


def _client(
    page_rows: list[tuple[Any, ...]] | None = None, **extra: Any
) -> tuple[TestClient, FakeConn, str]:
    answers: dict[str, Any] = {
        PAGE_MARK: [page_rows if page_rows is not None else [_row()]],
        COUNT_MARK: [[(67705,)]],
        CLOCK_MARK: [[(CLOCK_AS_OF,)]],
        GROUP_MARK: [[]],
    }
    answers.update(extra)
    conn = FakeConn(answers)
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    return client, conn, settings.session_secret.decode("ascii")


def _sql(conn: FakeConn, marker: str) -> tuple[str, Any]:
    for sql, params in conn.calls:
        if marker in sql:
            return " ".join(sql.split()), params
    raise AssertionError(f"no call with {marker!r}")


def test_the_inbox_needs_a_session() -> None:
    conn = FakeConn({})
    client = TestClient(create_app(make_settings(), pool=FakePool(conn)))
    response = client.get("/api/inbox")
    assert response.status_code == 401
    assert response.json() == {"reason_code": "UNAUTHENTICATED"}


def test_a_page_has_the_contract_shape_and_values() -> None:
    client, _, _ = _client([_row(owners=["ana.clerk"])])
    response = client.get("/api/inbox")
    assert response.status_code == 200
    body = response.json()
    assert body["as_of"] == "2026-12-01T00:00:00Z"
    assert body["total_groups"] == 67705
    assert body["next_cursor"] is None
    group = body["groups"][0]
    assert group == {
        "po_id": PO,
        "supplier": {"id": "sup.bpi.vendorID_0003", "name": "Acme GmbH", "risk_band": "RED"},
        "n_open": 3,
        "max_severity": "HIGH",
        "value_at_risk_eur": "1234.50",
        "rules": ["R1", "R3"],
        "oldest_evidence_at": "2026-11-01T00:00:00Z",
        "age_days": 30,
        "owners": ["ana.clerk"],
    }


def test_age_counts_from_now_when_the_clock_is_later_than_now() -> None:
    client, _, _ = _client(
        [_row()], **{CLOCK_MARK: [[(datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC),)]]}
    )
    group = client.get("/api/inbox").json()["groups"][0]
    expected = (datetime.now(UTC) - OLDEST).days
    assert abs(group["age_days"] - expected) <= 1


def test_a_group_with_no_supplier_row_and_no_owner_is_still_listed() -> None:
    client, _, _ = _client([_row(supplier=None, band=None, owners=None)])
    group = client.get("/api/inbox").json()["groups"][0]
    assert group["supplier"] is None
    assert group["owners"] == []


def test_the_clock_row_missing_gives_a_null_as_of() -> None:
    client, _, _ = _client(**{CLOCK_MARK: [[]]})
    body = client.get("/api/inbox").json()
    assert body["as_of"] is None
    assert body["groups"][0]["age_days"] is not None  # counted from now


def test_a_full_page_gives_a_cursor_that_points_at_its_last_row() -> None:
    client, _, _ = _client([_row(priority="9.0000")], **{})
    body = client.get("/api/inbox", params={"limit": 1}).json()
    cursor = body["next_cursor"]
    assert cursor is not None
    decoded = inbox.decode_cursor(cursor)
    assert decoded == (Decimal("9.0000"), PO)


def test_the_next_page_uses_the_keyset_predicate_not_offset() -> None:
    client, conn, _ = _client([_row()])
    cursor = inbox.encode_cursor(Decimal("12.3400"), PO)
    response = client.get("/api/inbox", params={"cursor": cursor, "limit": 50})
    assert response.status_code == 200
    sql, params = _sql(conn, PAGE_MARK)
    assert (
        "g.group_priority < %(prio)s OR (g.group_priority = %(prio)s AND g.po_id > %(po)s)" in sql
    )
    assert "OFFSET" not in sql.upper()
    assert params["prio"] == Decimal("12.3400")
    assert params["po"] == PO
    assert params["limit"] == 50
    assert "ORDER BY g.group_priority DESC, g.po_id ASC" in sql


def test_the_first_page_has_no_keyset_clause() -> None:
    client, conn, _ = _client([_row()])
    client.get("/api/inbox")
    sql, params = _sql(conn, PAGE_MARK)
    assert "g.group_priority < %(prio)s" not in sql
    assert "prio" not in params


def test_the_rule_and_severity_filters_are_bound_parameters() -> None:
    client, conn, _ = _client([_row()])
    response = client.get("/api/inbox", params={"rule": "R1", "severity": "HIGH"})
    assert response.status_code == 200
    sql, params = _sql(conn, PAGE_MARK)
    assert "%(rule)s = ANY (g.rules)" in sql
    assert "g.max_severity_rank = %(sev)s" in sql
    assert params["rule"] == "R1"
    assert params["sev"] == 3
    count_sql, count_params = _sql(conn, COUNT_MARK)
    assert "%(rule)s = ANY (g.rules)" in count_sql
    assert count_params["sev"] == 3


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": 201}, "limit"),
        ({"limit": "many"}, "limit"),
        ({"rule": "R9"}, "rule"),
        ({"severity": "CRITICAL"}, "severity"),
    ],
)
def test_a_bad_filter_or_limit_is_refused_by_field(query: dict[str, Any], field: str) -> None:
    client, _, _ = _client()
    response = client.get("/api/inbox", params=query)
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": field}


@pytest.mark.parametrize(
    "raw",
    [
        "not base64 !!",
        base64.urlsafe_b64encode(b"[]").decode("ascii"),
        base64.urlsafe_b64encode(json.dumps({"p": "x", "o": PO}).encode()).decode("ascii"),
        base64.urlsafe_b64encode(json.dumps({"p": "1.0", "o": "bad id"}).encode()).decode("ascii"),
        base64.urlsafe_b64encode(json.dumps({"p": 1, "o": PO}).encode()).decode("ascii"),
    ],
)
def test_a_bad_cursor_is_invalid_cursor(raw: str) -> None:
    client, _, _ = _client()
    response = client.get("/api/inbox", params={"cursor": raw})
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_CURSOR"}


def test_a_cursor_round_trips() -> None:
    cursor = inbox.encode_cursor(Decimal("3.5000"), PO)
    assert inbox.decode_cursor(cursor) == (Decimal("3.5000"), PO)


def test_the_page_never_joins_the_risk_table_before_the_limit() -> None:
    client, conn, _ = _client([_row()])
    client.get("/api/inbox")
    sql, _ = _sql(conn, PAGE_MARK)
    limit_at = sql.index("LIMIT %(limit)s")
    join_at = sql.index("LEFT JOIN feat.supplier_risk")
    assert limit_at < join_at  # the 50 rows are chosen first; the join runs for those only
    assert "r.as_of = (SELECT max(as_of) FROM feat.supplier_risk)" in sql


def test_the_group_exceptions_are_live_and_leave_out_resolved() -> None:
    rows = [
        (
            "exc.dq1.poi.bpi.2000000005_00002",
            "DQ1",
            "HIGH",
            "ASSIGNED",
            Decimal("900.00"),
            "po_item",
            "poi.bpi.2000000005_00002",
            None,
            "ana.clerk",
            Decimal("0.5000"),
            None,
            None,
            None,
        )
    ]
    client, conn, _ = _client(**{GROUP_MARK: [rows]})
    response = client.get(f"/api/inbox/{PO}/exceptions")
    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "exc.dq1.poi.bpi.2000000005_00002",
            "rule_id": "DQ1",
            "severity": "HIGH",
            "status": "ASSIGNED",
            "value_at_risk_eur": "900.00",
            "subject_type": "po_item",
            "subject_key": "poi.bpi.2000000005_00002",
            "invoice_id": None,
            "owner": "ana.clerk",
            "priority": "0.5000",
            "recommended_action": None,
            "snoozed_until": None,
            "dismiss_label": None,
        }
    ]
    sql, params = _sql(conn, GROUP_MARK)
    assert "e.status <> 'RESOLVED'" in sql
    assert params == {"po": PO}


def test_an_empty_group_is_an_empty_list() -> None:
    client, _, _ = _client(**{GROUP_MARK: [[]]})
    assert client.get(f"/api/inbox/{PO}/exceptions").json() == []


def test_a_bad_po_id_in_the_path_is_refused_by_field() -> None:
    client, _, _ = _client()
    response = client.get("/api/inbox/not-a-po/exceptions")
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "po_id"}


def test_the_group_exceptions_need_a_session() -> None:
    conn = FakeConn({})
    client = TestClient(create_app(make_settings(), pool=FakePool(conn)))
    assert client.get(f"/api/inbox/{PO}/exceptions").status_code == 401
