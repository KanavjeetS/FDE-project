"""Supplier page: the record, the risk and its trend, the legal-entity tree (recursive SQL, teaching
link badge), open POs and invoices, exceptions and e-mails."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app

SUP = "sup.bpi.vendorID_0003"
LE = "le.bpi.card"
PARENT = "le.bpi.parent"
CHILD = "le.bpi.child"
M_SUPPLIER = "FROM ont.supplier WHERE id = %(id)s"
M_TREND = "FROM feat.supplier_risk WHERE supplier_id"
M_CARD = "reporting_exceptions, parent_id FROM ont.legal_entity"
M_UP = "WITH RECURSIVE chain AS"
M_DOWN = "WITH RECURSIVE subtree AS"
M_PROP = "FROM ont.property WHERE (object_type, name)"
M_POS = "FROM ont.purchase_order WHERE supplier_id = %(id)s AND status IN"
M_INVOICES = "FROM ont.invoice WHERE supplier_id = %(id)s AND status = 'SUBMITTED'"
M_EXC = "FROM ont.exception e WHERE e.status <> 'RESOLVED' AND (e.supplier_id"
M_MAILS = "FROM ont.email WHERE supplier_id"
T = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


def _supplier(le: str | None = LE) -> tuple[Any, ...]:
    return (SUP, "V0003", "Acme GmbH", False, "A", "NET30", le)


def _client(**answers: Any) -> tuple[TestClient, FakeConn]:
    base: dict[str, Any] = {
        M_SUPPLIER: [[_supplier()]],
        M_TREND: [
            [
                (T, Decimal("42.00"), "AMBER", {"late": 0.2}),
                (datetime(2026, 10, 31, tzinfo=UTC), Decimal("30.00"), "GREEN", {}),
            ]
        ],
        M_CARD: [[(LE, "529900T8BM49AURSDO55", "Acme Holding", "ISSUED", "DE", None, PARENT)]],
        M_UP: [[(PARENT, "529900PARENT0000000", "Acme Group", 1)]],
        M_DOWN: [[]],
        M_PROP: [
            [
                ("supplier", "legal_entity_id", "assigned_for_teaching"),
                ("legal_entity", "parent_id", "assigned_for_teaching"),
            ]
        ],
        M_POS: [[]],
        M_INVOICES: [[]],
        M_EXC: [[]],
        M_MAILS: [[]],
    }
    base.update(answers)
    conn = FakeConn(base)
    settings = make_settings()
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    return client, conn


def test_the_supplier_page_needs_a_session() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    assert client.get(f"/api/suppliers/{SUP}").status_code == 401


def test_an_unknown_supplier_is_not_found() -> None:
    client, _ = _client(**{M_SUPPLIER: [[]]})
    response = client.get(f"/api/suppliers/{SUP}")
    assert response.status_code == 404
    assert response.json() == {"reason_code": "SUPPLIER_NOT_FOUND"}


def test_a_bad_supplier_id_is_refused_by_field() -> None:
    client, _ = _client()
    response = client.get("/api/suppliers/not-a-supplier")
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "id"}


def test_the_page_has_the_contract_shape_and_the_risk() -> None:
    client, _ = _client()
    body = client.get(f"/api/suppliers/{SUP}").json()
    assert set(body) == {
        "supplier",
        "risk",
        "trend",
        "legal_entity",
        "open_pos",
        "open_invoices",
        "exceptions",
        "emails",
    }
    assert body["supplier"] == {
        "id": SUP,
        "vendor_code": "V0003",
        "name": "Acme GmbH",
        "blocked_for_invoices": False,
        "rating": "A",
        "payment_terms": "NET30",
        "legal_entity_id": LE,
    }
    assert body["risk"] == {
        "score": "42.00",
        "band": "AMBER",
        "contributions": {"late": 0.2},
        "as_of": "2026-11-30T08:00:00Z",
    }


def test_the_trend_is_oldest_first() -> None:
    client, _ = _client()
    trend = client.get(f"/api/suppliers/{SUP}").json()["trend"]
    assert [item["band"] for item in trend] == ["GREEN", "AMBER"]
    assert trend[0] == {"as_of": "2026-10-31T00:00:00Z", "score": "30.00", "band": "GREEN"}


def test_no_risk_score_gives_null_risk_and_an_empty_trend() -> None:
    client, _ = _client(**{M_TREND: [[]]})
    body = client.get(f"/api/suppliers/{SUP}").json()
    assert body["risk"] is None
    assert body["trend"] == []


def test_the_legal_entity_card_ancestors_and_teaching_link() -> None:
    client, _ = _client()
    legal = client.get(f"/api/suppliers/{SUP}").json()["legal_entity"]
    assert legal["card"] == {
        "id": LE,
        "lei": "529900T8BM49AURSDO55",
        "legal_name": "Acme Holding",
        "status": "ISSUED",
        "jurisdiction": "DE",
        "reporting_exceptions": None,
    }
    assert legal["teaching_link"] is True
    assert legal["ancestors"] == [
        {"id": PARENT, "lei": "529900PARENT0000000", "legal_name": "Acme Group", "depth": 1}
    ]
    assert legal["children"] == []


def test_children_come_flat_in_path_order_with_their_parent_link_badge() -> None:
    child_rows = [(CHILD, "529900CHILD00000000", "Acme Sub", LE, 1, [LE, CHILD])]
    client, _ = _client(**{M_DOWN: [child_rows]})
    children = client.get(f"/api/suppliers/{SUP}").json()["legal_entity"]["children"]
    assert children == [
        {
            "id": CHILD,
            "lei": "529900CHILD00000000",
            "legal_name": "Acme Sub",
            "parent_id": LE,
            "depth": 1,
            "parent_link_teaching": True,
        }
    ]


def test_without_a_teaching_property_the_badges_are_false() -> None:
    client, _ = _client(**{M_PROP: [[]]})
    legal = client.get(f"/api/suppliers/{SUP}").json()["legal_entity"]
    assert legal["teaching_link"] is False


def test_a_supplier_without_a_legal_entity_has_no_card_and_no_tree() -> None:
    client, conn = _client(**{M_SUPPLIER: [[_supplier(le=None)]]})
    legal = client.get(f"/api/suppliers/{SUP}").json()["legal_entity"]
    assert legal == {"card": None, "teaching_link": False, "ancestors": [], "children": []}
    assert not [sql for sql, _ in conn.calls if M_CARD in sql]


def test_a_legal_entity_row_missing_gives_a_null_card() -> None:
    client, _ = _client(**{M_CARD: [[]]})
    legal = client.get(f"/api/suppliers/{SUP}").json()["legal_entity"]
    assert legal["card"] is None


def test_the_trees_are_recursive_with_a_depth_bound() -> None:
    client, conn = _client()
    client.get(f"/api/suppliers/{SUP}")
    up = next(sql for sql, _ in conn.calls if M_UP in sql)
    down = next(sql for sql, _ in conn.calls if M_DOWN in sql)
    assert "depth < 50" in up
    assert "depth < 20" in down
    assert "NOT l.id = ANY(subtree.path)" in down  # a cycle in the data cannot loop


def test_open_pos_invoices_exceptions_and_emails_are_listed() -> None:
    client, _ = _client(
        **{
            M_POS: [[("po.bpi.one", "4500001", "APPROVED", Decimal("900.00"), "PO-00001")]],
            M_INVOICES: [
                [
                    (
                        "inv.bpi.one",
                        "ACC-PINV-1",
                        "SUBMITTED",
                        Decimal("100.00"),
                        Decimal("100.00"),
                        T,
                        True,
                    )
                ]
            ],
            M_EXC: [[("exc.r1.one", "R1", "HIGH", "OPEN", Decimal("100.00"), "inv.bpi.one")]],
            M_MAILS: [
                [
                    (
                        "eml.bpi.0123456789abcdef0123456789abcdef",
                        "Late delivery",
                        "OUTBOUND",
                        "SENT",
                        T,
                    )
                ]
            ],
        }
    )
    body = client.get(f"/api/suppliers/{SUP}").json()
    assert body["open_pos"] == [
        {
            "id": "po.bpi.one",
            "document_no": "4500001",
            "status": "APPROVED",
            "grand_total_eur": "900.00",
            "erp_name": "PO-00001",
        }
    ]
    assert body["open_invoices"] == [
        {
            "id": "inv.bpi.one",
            "erp_name": "ACC-PINV-1",
            "status": "SUBMITTED",
            "amount_eur": "100.00",
            "outstanding_eur": "100.00",
            "posted_at": "2026-11-30T08:00:00Z",
            "on_hold": True,
        }
    ]
    assert body["exceptions"] == [
        {
            "id": "exc.r1.one",
            "rule_id": "R1",
            "severity": "HIGH",
            "status": "OPEN",
            "value_at_risk_eur": "100.00",
            "subject_key": "inv.bpi.one",
        }
    ]
    assert body["emails"] == [
        {
            "id": "eml.bpi.0123456789abcdef0123456789abcdef",
            "subject": "Late delivery",
            "direction": "OUTBOUND",
            "status": "SENT",
            "sent_at": "2026-11-30T08:00:00Z",
        }
    ]


def test_the_exception_query_reaches_through_the_orders_and_invoices() -> None:
    client, conn = _client()
    client.get(f"/api/suppliers/{SUP}")
    sql = next(sql for sql, _ in conn.calls if M_EXC in sql)
    assert "e.purchase_order_id IN ( SELECT po.id FROM ont.purchase_order po" in sql
    assert "WHERE po.supplier_id = %(id)s )" in sql
    assert "e.invoice_id IN (SELECT inv.id FROM ont.invoice inv" in sql
    assert "WHERE inv.supplier_id = %(id)s)" in sql
