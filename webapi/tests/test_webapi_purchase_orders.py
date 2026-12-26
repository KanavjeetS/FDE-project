"""Purchase order page: the three-way match grid, the process path against its reference, the
deviations of D1 to D7, and the ERPNext deep links."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from webapi_support import FakeConn, FakePool, login, make_settings
from webapi_support import LoopbackClient as TestClient

from ct_webapi.app import create_app
from ct_webapi.routes import purchase_orders
from ct_webapi.routes.purchase_orders import match_status

PO = "po.bpi.companyID_0000.2000000005"
ITEM = "poi.bpi.2000000005_00002"
GR = "gr.bpi.4507021930_00230.0015"
INV = "inv.bpi.2000000005_00002.0001"
M_PO = "FROM ont.purchase_order WHERE id = %(id)s"
M_ITEMS = "FROM ont.po_item pi LEFT JOIN ont.material m"
M_GR = "FROM ont.goods_receipt WHERE po_item_id = ANY"
M_INV = "FROM ont.invoice WHERE po_item_id = ANY"
M_EVENTS = "FROM ont.event_object eo JOIN ont.process_event pe"
M_DEV = "FROM feat.conformance_violation WHERE item_id = ANY"
M_EXT = "FROM ont.external_id WHERE system = 'erpnext' AND object_key = ANY"
T = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)


def _po() -> tuple[Any, ...]:
    return (
        PO,
        "4500000005",
        "Acme Ltd",
        "APPROVED",
        Decimal("100.00"),
        date(2026, 8, 30),
        "sup.bpi.vendorID_0003",
        "PO-00005",
    )


def _item(flow: str = "THREE_WAY_INV_AFTER_GR") -> tuple[Any, ...]:
    return (
        ITEM,
        "mat.bpi.1",
        "RAW",
        "Direct",
        flow,
        Decimal("100.00"),
        2,
        Decimal("50.00"),
        date(2026, 9, 15),
    )


def _client(
    settings_overrides: dict[str, Any] | None = None, **answers: Any
) -> tuple[TestClient, FakeConn]:
    base: dict[str, Any] = {
        M_PO: [[_po()]],
        M_ITEMS: [[_item()]],
        M_GR: [[(GR, ITEM, 2, Decimal("100.00"))]],
        M_INV: [[(INV, ITEM, Decimal("100.00"), "SUBMITTED", False)]],
        M_EVENTS: [
            [
                (ITEM, "Create Purchase Order Item", T),
                (ITEM, "Record Goods Receipt", T),
                (ITEM, "Record Invoice Receipt", T),
                (ITEM, "Clear Invoice", T),
                (ITEM, "Change Price", T),
            ]
        ],
        M_DEV: [[(ITEM, "D1", {"gap": 1})]],
        M_EXT: [
            [
                (PO, "Purchase Order", "PO-00005"),
                (GR, "Purchase Receipt", "MAT-PRE-2026-00656"),
            ]
        ],
    }
    base.update(answers)
    conn = FakeConn(base)
    settings = make_settings(**(settings_overrides or {}))
    client = TestClient(create_app(settings, pool=FakePool(conn)))
    login(client, settings)
    return client, conn


@pytest.mark.parametrize(
    ("flow", "po_value", "gr", "inv", "expected"),
    [
        ("THREE_WAY_INV_AFTER_GR", "100", (1, "100"), (1, "100"), "MATCHED"),
        ("THREE_WAY_INV_AFTER_GR", "100", (1, "100"), (0, "0"), "NO_INVOICE"),
        ("THREE_WAY_INV_AFTER_GR", "100", (0, "0"), (1, "100"), "NO_GOODS_RECEIPT"),
        ("THREE_WAY_INV_AFTER_GR", "100", (1, "100"), (1, "110"), "INVOICE_VALUE_DIFFERS"),
        ("THREE_WAY_INV_BEFORE_GR", "100", (1, "90"), (1, "100"), "GR_VALUE_DIFFERS"),
        ("TWO_WAY", "100", (0, "0"), (1, "100"), "MATCHED"),
        ("TWO_WAY", "100", (0, "0"), (1, "100.005"), "MATCHED"),  # within a cent
        ("CONSIGNMENT", "100", (1, "100"), (0, "0"), "MATCHED"),
        ("CONSIGNMENT", "100", (0, "0"), (0, "0"), "NO_GOODS_RECEIPT"),
        (None, "100", (0, "0"), (0, "0"), "NOT_ASSESSED"),
    ],
)
def test_the_match_status_of_one_item(
    flow: str | None,
    po_value: str,
    gr: tuple[int, str],
    inv: tuple[int, str],
    expected: str,
) -> None:
    assert (
        match_status(flow, Decimal(po_value), gr[0], Decimal(gr[1]), inv[0], Decimal(inv[1]))
        == expected
    )


def test_the_page_needs_a_session() -> None:
    client = TestClient(create_app(make_settings(), pool=FakePool(FakeConn({}))))
    assert client.get(f"/api/purchase-orders/{PO}").status_code == 401


def test_an_unknown_order_is_not_found() -> None:
    client, _ = _client(**{M_PO: [[]]})
    response = client.get(f"/api/purchase-orders/{PO}")
    assert response.status_code == 404
    assert response.json() == {"reason_code": "PO_NOT_FOUND"}


def test_a_bad_order_id_is_refused_by_field() -> None:
    client, _ = _client()
    response = client.get("/api/purchase-orders/nope")
    assert response.status_code == 422
    assert response.json() == {"reason_code": "INVALID_REQUEST", "field": "id"}


def test_the_page_has_the_contract_shape() -> None:
    client, _ = _client()
    body = client.get(f"/api/purchase-orders/{PO}").json()
    assert set(body) == {"po", "items", "match", "process", "erp_links"}
    assert body["po"] == {
        "id": PO,
        "document_no": "4500000005",
        "company": "Acme Ltd",
        "status": "APPROVED",
        "grand_total_eur": "100.00",
        "order_date": "2026-08-30",
        "supplier_id": "sup.bpi.vendorID_0003",
        "erp_name": "PO-00005",
    }
    assert body["items"] == [
        {
            "id": ITEM,
            "material_id": "mat.bpi.1",
            "item_type": "RAW",
            "spend_area": "Direct",
            "flow_type": "THREE_WAY_INV_AFTER_GR",
            "net_value_eur": "100.00",
            "quantity": 2,
            "unit_price_eur": "50.00",
            "promised_date": "2026-09-15",
        }
    ]


def test_the_match_grid_sums_receipts_and_invoices_per_item() -> None:
    client, _ = _client()
    grid = client.get(f"/api/purchase-orders/{PO}").json()["match"]
    assert grid == [
        {
            "item_id": ITEM,
            "material": "mat.bpi.1",
            "po_qty": 2,
            "po_value": "100.00",
            "gr_qty": 2,
            "gr_value": "100.00",
            "inv_qty": None,
            "inv_value": "100.00",
            "status": "MATCHED",
        }
    ]


def test_cancelled_invoices_are_left_out_of_the_match() -> None:
    client, _ = _client(**{M_INV: [[(INV, ITEM, Decimal("100.00"), "CANCELLED", False)]]})
    row = client.get(f"/api/purchase-orders/{PO}").json()["match"][0]
    assert row["inv_value"] == "0.00"
    assert row["status"] == "NO_INVOICE"


def test_the_process_path_marks_events_against_the_reference() -> None:
    client, _ = _client()
    process = client.get(f"/api/purchase-orders/{PO}").json()["process"]
    assert process["flow_type"] == "THREE_WAY_INV_AFTER_GR"
    assert process["reference"] == [
        "Create Purchase Order Item",
        "Record Goods Receipt",
        "Record Invoice Receipt",
        "Clear Invoice",
    ]
    assert [event["activity"] for event in process["events"]] == [
        "Create Purchase Order Item",
        "Record Goods Receipt",
        "Record Invoice Receipt",
        "Clear Invoice",
        "Change Price",
    ]
    assert [event["in_reference"] for event in process["events"]] == [True, True, True, True, False]
    assert process["events"][0] == {
        "at": "2026-09-01T10:00:00Z",
        "activity": "Create Purchase Order Item",
        "item_id": ITEM,
        "in_reference": True,
    }


def test_the_deviations_carry_their_check_and_evidence() -> None:
    client, _ = _client()
    deviations = client.get(f"/api/purchase-orders/{PO}").json()["process"]["deviations"]
    assert deviations == [{"item_id": ITEM, "check_id": "D1", "evidence": {"gap": 1}}]


def test_the_erp_links_carry_a_deep_link_to_each_document() -> None:
    client, _ = _client()
    links = client.get(f"/api/purchase-orders/{PO}").json()["erp_links"]
    assert links == [
        {
            "type": "Purchase Order",
            "name": "PO-00005",
            "url": "http://erp.test/app/purchase-order/PO-00005",
        },
        {
            "type": "Purchase Receipt",
            "name": "MAT-PRE-2026-00656",
            "url": "http://erp.test/app/purchase-receipt/MAT-PRE-2026-00656",
        },
    ]


def test_without_an_erp_base_url_the_links_have_no_url() -> None:
    client, _ = _client({"erp_public_url": ""})
    links = client.get(f"/api/purchase-orders/{PO}").json()["erp_links"]
    assert all(link["url"] is None for link in links)


def test_an_order_without_items_has_no_flow_and_an_empty_reference() -> None:
    client, _ = _client(
        **{M_ITEMS: [[]], M_GR: [[]], M_INV: [[]], M_EVENTS: [[]], M_DEV: [[]], M_EXT: [[]]}
    )
    body = client.get(f"/api/purchase-orders/{PO}").json()
    assert body["items"] == []
    assert body["match"] == []
    assert body["process"] == {"flow_type": None, "events": [], "reference": [], "deviations": []}
    assert body["erp_links"] == []


def test_the_event_query_reads_the_order_and_its_items() -> None:
    client, conn = _client()
    client.get(f"/api/purchase-orders/{PO}")
    params = next(params for sql, params in conn.calls if M_EVENTS in sql)
    assert {PO, ITEM} <= set(params["keys"])


def test_the_purchase_order_module_exposes_its_router() -> None:
    assert purchase_orders.router.prefix == "/api"
