"""Host tests for the projection input file (task 3.18, spec section 7.3).

Pure: the module under test does not import frappe, so these run on the host with plain pytest.
The fixture `fixtures/input_min.jsonl` is the shared contract file; D3's host test checks it too.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]  # erpnext/ct_hooks: holds the ct_hooks package
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection.input import (  # noqa: E402
    GoodsReceipt,
    InputError,
    Invoice,
    Item,
    Meta,
    Payment,
    PurchaseOrder,
    Supplier,
    User,
    read,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "input_min.jsonl"


def _meta() -> dict[str, Any]:
    return {
        "abbr": "C0",
        "company": "companyID_0000",
        "counts": {},
        "cutover": "2020-01-01",
        "load_id": "unit",
        "sample_sha256": "a" * 64,
        "t": "meta",
        "version": 1,
    }


def _user(key: str = "emp.0001") -> dict[str, Any]:
    return {"email": "emp-0001@bpi.example", "full_name": "Alice Buyer", "key": key, "t": "user"}


def _po(key: str = "po.0001", ts: str = "2019-03-01T09:00:00.000000") -> dict[str, Any]:
    return {
        "date": "2019-03-01",
        "grand_total": "100.00",
        "items": [
            {
                "amount": "100.00",
                "item": "mat.0001",
                "key": "poi.0001.1",
                "qty": "10",
                "rate": "10.00",
                "schedule_date": "2019-03-10",
            }
        ],
        "key": key,
        "owner": "emp.0001",
        "supplier": "sup.0001",
        "t": "po",
        "ts": ts,
    }


def _gr(ts: str = "2019-03-01T09:00:00.000000") -> dict[str, Any]:
    return {
        "key": "gr.0001",
        "owner": "emp.0001",
        "po": "po.0001",
        "poi": "poi.0001.1",
        "qty": "10",
        "rate": "10.00",
        "t": "gr",
        "ts": ts,
    }


def _write(path: Path, records: list[dict[str, Any]]) -> Path:
    lines = [json.dumps(record, sort_keys=True) for record in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_fixture_parses_into_every_record_type() -> None:
    records = list(read(FIXTURE))
    counts = Counter(type(record).__name__ for record in records)
    assert counts == {
        "Meta": 1,
        "User": 2,
        "Supplier": 2,
        "Item": 3,
        "PurchaseOrder": 2,
        "GoodsReceipt": 2,
        "Invoice": 3,
        "Payment": 1,
    }


def test_fixture_meta_is_first_and_typed() -> None:
    first = next(iter(read(FIXTURE)))
    assert isinstance(first, Meta)
    assert first.version == 1
    assert first.company == "companyID_0000"
    assert first.abbr == "C0"
    assert first.cutover == date(2020, 1, 1)


def test_fixture_masters_precede_documents_and_money_is_decimal() -> None:
    records = list(read(FIXTURE))
    masters = (User, Supplier, Item)
    last_master = max(i for i, r in enumerate(records) if isinstance(r, masters))
    first_doc = min(i for i, r in enumerate(records) if isinstance(r, PurchaseOrder))
    assert last_master < first_doc
    po = next(r for r in records if isinstance(r, PurchaseOrder))
    assert po.grand_total == Decimal("150.00")
    assert isinstance(po.grand_total, Decimal)
    assert po.items[0].amount == Decimal("100.00")


def test_fixture_has_one_r4_invoice_without_po() -> None:
    invoices = [r for r in read(FIXTURE) if isinstance(r, Invoice)]
    unlinked = [inv for inv in invoices if inv.po is None]
    assert [inv.key for inv in unlinked] == ["inv.0002"]
    assert unlinked[0].poi is None
    assert unlinked[0].on_hold is True
    assert unlinked[0].hold_comment == "Price check with supplier"


def test_fixture_payment_and_receipt_links() -> None:
    records = list(read(FIXTURE))
    payment = next(r for r in records if isinstance(r, Payment))
    assert payment.inv == "inv.0001"
    assert payment.amount == Decimal("100.00")
    receipts = [r for r in records if isinstance(r, GoodsReceipt)]
    assert {r.po for r in receipts} == {"po.0001", "po.0002"}


def test_valid_minimal_file_parses(tmp_path: Path) -> None:
    path = _write(tmp_path / "in.jsonl", [_meta(), _user(), _po(), _gr()])
    assert [type(r).__name__ for r in read(path)] == [
        "Meta",
        "User",
        "PurchaseOrder",
        "GoodsReceipt",
    ]


def test_unknown_field_refused_with_line_number(tmp_path: Path) -> None:
    bad = _user() | {"bogus": 1}
    path = _write(tmp_path / "in.jsonl", [_meta(), bad])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2
    assert "bogus" in info.value.reason


def test_missing_field_refused(tmp_path: Path) -> None:
    bad = _user()
    del bad["email"]
    path = _write(tmp_path / "in.jsonl", [_meta(), bad])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2
    assert "email" in info.value.reason


def test_float_money_refused_with_line_number(tmp_path: Path) -> None:
    bad = _po()
    bad["grand_total"] = 100.0
    path = _write(tmp_path / "in.jsonl", [_meta(), bad])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2
    assert "grand_total" in info.value.reason


def test_out_of_order_document_refused(tmp_path: Path) -> None:
    later = _po(key="po.0002", ts="2019-03-05T10:00:00.000000")
    earlier = _po(key="po.0001", ts="2019-03-01T09:00:00.000000")
    path = _write(tmp_path / "in.jsonl", [_meta(), later, earlier])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 3


def test_same_timestamp_ordered_by_type_rank(tmp_path: Path) -> None:
    ts = "2019-03-01T09:00:00.000000"
    ok = _write(tmp_path / "ok.jsonl", [_meta(), _po(ts=ts), _gr(ts=ts)])
    assert len(list(read(ok))) == 3
    bad = _write(tmp_path / "bad.jsonl", [_meta(), _gr(ts=ts), _po(ts=ts)])
    with pytest.raises(InputError) as info:
        list(read(bad))
    assert info.value.line_no == 3


def test_master_after_document_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "in.jsonl", [_meta(), _po(), _user()])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 3


def test_meta_must_be_first(tmp_path: Path) -> None:
    path = _write(tmp_path / "in.jsonl", [_user(), _meta()])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 1


def test_invalid_json_refused_with_line_number(tmp_path: Path) -> None:
    path = tmp_path / "in.jsonl"
    path.write_text(json.dumps(_meta()) + "\n{bad json\n", encoding="utf-8")
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2


def test_timestamp_must_be_naive_utc_with_microseconds(tmp_path: Path) -> None:
    path = _write(tmp_path / "in.jsonl", [_meta(), _po(ts="2019-03-01 09:00:00")])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2
    assert "ts" in info.value.reason


def test_invoice_without_po_needs_null_poi(tmp_path: Path) -> None:
    inv = {
        "amount": "25.00",
        "bill_no": "BN-1",
        "due_date": "2019-04-15",
        "hold_comment": None,
        "key": "inv.0001",
        "on_hold": False,
        "owner": "emp.0001",
        "po": None,
        "poi": "poi.0001.1",
        "qty": "1",
        "rate": "25.00",
        "supplier": "sup.0001",
        "t": "inv",
        "ts": "2019-03-13T09:00:00.000000",
    }
    path = _write(tmp_path / "in.jsonl", [_meta(), inv])
    with pytest.raises(InputError) as info:
        list(read(path))
    assert info.value.line_no == 2
