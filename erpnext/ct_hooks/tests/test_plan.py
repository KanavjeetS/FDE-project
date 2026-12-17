"""Host tests for the pure projection plan (task 3.19, spec sections 8.2 and 8.4).

plan.py builds the ERPNext document dictionaries; run.py and backfill.py apply them. Nothing here
imports frappe, so the tests run on the host with plain pytest.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]  # erpnext/ct_hooks: holds the ct_hooks package
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection.input import (  # noqa: E402
    GoodsReceipt,
    Invoice,
    Payment,
    POItem,
    PurchaseOrder,
)
from ct_hooks.projection.plan import (  # noqa: E402
    DOCTYPE_OF_PREFIX,
    NO_ITEM_KEY,
    Context,
    PlanError,
    pe_overrides,
    pi_item_overrides,
    pi_overrides,
    pi_standalone_doc,
    po_doc,
    posting,
    pr_item_overrides,
    pr_overrides,
    reference_of,
    scenario_ts,
)

CTX = Context(
    company="companyID_0000",
    abbr="C0",
    cash_account="Cash In Hand - C0",
    suppliers={"sup.0001": "V-0001"},
    items={
        "mat.0001": "MAT-0123456789ABCDEF",
        "mat.0002": "MAT-0123456789ABCDE0",
        NO_ITEM_KEY: "MAT-UNSPECIFIED",
    },
)


def _po() -> PurchaseOrder:
    return PurchaseOrder(
        line_no=2,
        key="po.0001",
        ts=datetime(2019, 3, 1, 9, 0, 0),
        date=date(2019, 3, 1),
        supplier="sup.0001",
        owner="emp.0002",
        grand_total=Decimal("150.00"),
        items=(
            POItem(
                key="poi.0001.1",
                item="mat.0001",
                qty=Decimal("10"),
                rate=Decimal("10.00"),
                amount=Decimal("100.00"),
                schedule_date=date(2019, 3, 10),
            ),
            POItem(
                key="poi.0001.2",
                item="mat.0002",
                qty=Decimal("5"),
                rate=Decimal("10.00"),
                amount=Decimal("50.00"),
                schedule_date=date(2019, 3, 15),
            ),
        ),
    )


def _gr() -> GoodsReceipt:
    return GoodsReceipt(
        line_no=3,
        key="gr.0001",
        ts=datetime(2019, 3, 8, 8, 0, 0),
        po="po.0001",
        poi="poi.0001.1",
        qty=Decimal("10"),
        rate=Decimal("10.00"),
        owner="emp.0001",
    )


def _invoice(**overrides: object) -> Invoice:
    base: dict[str, object] = {
        "line_no": 4,
        "key": "inv.0001",
        "ts": datetime(2019, 3, 9, 9, 0, 0),
        "po": "po.0001",
        "poi": "poi.0001.1",
        "supplier": "sup.0001",
        "bill_no": "BN-1001",
        "qty": Decimal("10"),
        "rate": Decimal("10.00"),
        "amount": Decimal("100.00"),
        "due_date": date(2019, 4, 8),
        "on_hold": False,
        "hold_comment": None,
        "owner": "emp.0001",
    }
    base.update(overrides)
    return Invoice(**base)  # type: ignore[arg-type]


def _payment() -> Payment:
    return Payment(
        line_no=5,
        key="pay.0001",
        ts=datetime(2019, 3, 25, 12, 0, 0),
        inv="inv.0001",
        amount=Decimal("100.00"),
        owner="emp.0001",
    )


# -- time handling ---------------------------------------------------------------------------------


def test_scenario_ts_keeps_microseconds() -> None:
    assert scenario_ts(datetime(2019, 3, 1, 9, 0, 0, 123456)) == "2019-03-01 09:00:00.123456"


def test_scenario_ts_converts_an_aware_time_to_utc() -> None:
    cet = timezone(timedelta(hours=1))
    moment = datetime(2019, 3, 1, 10, 0, 0, 5, tzinfo=cet)
    assert scenario_ts(moment) == "2019-03-01 09:00:00.000005"


def test_posting_splits_the_utc_day_and_the_time() -> None:
    moment = datetime(2019, 3, 1, 9, 0, 0, 1, tzinfo=UTC)
    assert posting(moment) == ("2019-03-01", "09:00:00.000001")


# -- purchase order --------------------------------------------------------------------------------


def test_po_doc_header_and_items() -> None:
    doc = po_doc(_po(), CTX)
    assert doc["doctype"] == "Purchase Order"
    assert doc["company"] == "companyID_0000"
    assert doc["supplier"] == "V-0001"
    assert doc["transaction_date"] == "2019-03-01"
    assert doc["schedule_date"] == "2019-03-15"  # the latest item schedule date
    assert doc["currency"] == "EUR"
    assert doc["conversion_rate"] == 1
    assert doc["set_warehouse"] == "Stores - C0"
    assert doc["ct_source_key"] == "po.0001"
    assert doc["ct_scenario_ts"] == "2019-03-01 09:00:00.000000"
    assert [row["ct_source_key"] for row in doc["items"]] == ["poi.0001.1", "poi.0001.2"]
    assert doc["items"][0] == {
        "item_code": "MAT-0123456789ABCDEF",
        "qty": "10",
        "rate": "10.00",
        "uom": "Nos",
        "stock_uom": "Nos",
        "conversion_factor": 1,
        "warehouse": "Stores - C0",
        "schedule_date": "2019-03-10",
        "ct_source_key": "poi.0001.1",
    }


def test_po_doc_totals_equal_the_sum_of_the_item_amounts() -> None:
    po = _po()
    doc = po_doc(po, CTX)
    total = sum(Decimal(row["qty"]) * Decimal(row["rate"]) for row in doc["items"])
    assert total == po.grand_total
    assert total == sum(item.amount for item in po.items)


def test_po_doc_refuses_an_unknown_supplier() -> None:
    ctx = replace(CTX, suppliers={})
    with pytest.raises(PlanError, match="supplier"):
        po_doc(_po(), ctx)


def test_po_doc_refuses_an_unknown_item() -> None:
    ctx = replace(CTX, items={"mat.0001": "MAT-0123456789ABCDEF"})
    with pytest.raises(PlanError, match="item"):
        po_doc(_po(), ctx)


# -- goods receipt, invoice, payment ---------------------------------------------------------------


def test_pr_overrides_post_at_the_event_time() -> None:
    assert pr_overrides(_gr()) == {
        "posting_date": "2019-03-08",
        "posting_time": "08:00:00.000000",
        "set_posting_time": 1,
        "ct_scenario_ts": "2019-03-08 08:00:00.000000",
        "ct_source_key": "gr.0001",
    }


def test_pr_item_overrides_receive_the_whole_quantity() -> None:
    assert pr_item_overrides(_gr()) == {"qty": "10", "received_qty": "10", "rate": "10.00"}


def test_pi_overrides_set_the_bill_fields_and_keep_stock_out() -> None:
    assert pi_overrides(_invoice()) == {
        "bill_no": "BN-1001",
        "bill_date": "2019-03-09",
        "due_date": "2019-04-08",
        "posting_date": "2019-03-09",
        "posting_time": "09:00:00.000000",
        "set_posting_time": 1,
        "update_stock": 0,
        "ct_scenario_ts": "2019-03-09 09:00:00.000000",
        "ct_source_key": "inv.0001",
    }


def test_pi_item_overrides_carry_quantity_and_rate() -> None:
    assert pi_item_overrides(_invoice()) == {"qty": "10", "rate": "10.00"}


def test_pi_standalone_doc_has_no_purchase_order_anywhere() -> None:
    invoice = _invoice(
        po=None, poi=None, key="inv.0002", bill_no="BN-1002", amount=Decimal("25.00")
    )
    doc = pi_standalone_doc(invoice, CTX)
    assert doc["doctype"] == "Purchase Invoice"
    assert doc["supplier"] == "V-0001"
    assert doc["currency"] == "EUR"
    assert doc["update_stock"] == 0
    assert doc["ct_source_key"] == "inv.0002"
    assert doc["items"] == [
        {
            "item_code": "MAT-UNSPECIFIED",
            "qty": "10",
            "rate": "10.00",
            "uom": "Nos",
            "stock_uom": "Nos",
            "conversion_factor": 1,
        }
    ]
    assert "purchase_order" not in json.dumps(doc)


def test_pi_standalone_doc_refuses_when_the_no_item_key_is_missing() -> None:
    invoice = _invoice(po=None, poi=None)
    ctx = replace(CTX, items={"mat.0001": "MAT-0123456789ABCDEF"})
    with pytest.raises(PlanError, match=r"mat\.none"):
        pi_standalone_doc(invoice, ctx)


def test_reference_of_keeps_the_event_id_of_a_three_part_key() -> None:
    assert reference_of("pay.bpi.e5") == "e5"
    assert reference_of("pay.0001") == "pay.0001"


def test_pe_overrides_set_reference_cash_account_and_amounts() -> None:
    assert pe_overrides(_payment(), CTX) == {
        "posting_date": "2019-03-25",
        "posting_time": "12:00:00.000000",
        "set_posting_time": 1,
        "reference_no": "pay.0001",
        "reference_date": "2019-03-25",
        "paid_from": "Cash In Hand - C0",
        "paid_amount": "100.00",
        "received_amount": "100.00",
        "ct_scenario_ts": "2019-03-25 12:00:00.000000",
        "ct_source_key": "pay.0001",
    }


def test_every_posting_override_sets_the_posting_time_flag() -> None:
    for overrides in (
        pr_overrides(_gr()),
        pi_overrides(_invoice()),
        pe_overrides(_payment(), CTX),
    ):
        assert overrides["set_posting_time"] == 1


def test_prefix_table_maps_each_kind_to_its_doctype() -> None:
    assert DOCTYPE_OF_PREFIX == {
        "po": "Purchase Order",
        "gr": "Purchase Receipt",
        "inv": "Purchase Invoice",
        "pay": "Payment Entry",
    }
