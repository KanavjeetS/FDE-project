"""Unit tests for the ontology builder's static facts (Phase 3, task 3.8; spec section 7)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES, ont_hash
from ct_dataplane.bridge.provenance import MIGRATION, parse_catalog, parse_tables
from ct_loader.build_ont.types import (
    CARRY_COLUMNS,
    COLUMNS,
    FLOW_TYPE,
    LINK_COLUMNS,
    TABLE_ORDER,
    TYPE_NAME,
    UnknownFlowTypeError,
    flow_type,
    unknown_flow_types,
)
from ct_loader.upsert import ORG_ID, hash_row

MIGRATION_SQL = MIGRATION.read_text(encoding="utf-8")
OBJECT_TABLES = tuple(name for name in TABLE_ORDER if name != "event_object")


def test_table_order_is_the_spec_order() -> None:
    assert TABLE_ORDER == (
        "organization",
        "supplier",
        "employee",
        "material",
        "purchase_order",
        "po_item",
        "purchase_requisition",
        "goods_receipt",
        "invoice",
        "payment",
        "process_event",
        "event_object",
    )


def test_columns_match_0006() -> None:
    declared = parse_tables(MIGRATION_SQL)
    for table in TABLE_ORDER:
        assert COLUMNS[table] == tuple(column.name for column in declared[table]), table


def test_type_names_exist_in_the_pack() -> None:
    assert set(TYPE_NAME) == set(OBJECT_TABLES)
    for table, type_name in TYPE_NAME.items():
        assert type_name in OBJECT_PROPERTIES, table
    assert TYPE_NAME["po_item"] == "PoItem"
    assert TYPE_NAME["purchase_order"] == "PurchaseOrder"


def test_carry_and_link_columns_exist() -> None:
    for table, carried in CARRY_COLUMNS.items():
        assert set(carried) <= set(COLUMNS[table]), table
    for table, links in LINK_COLUMNS.items():
        assert set(links) <= set(COLUMNS[table]), table


def test_carry_columns_are_section_7_1() -> None:
    assert CARRY_COLUMNS["supplier"] == (
        "contact_email",
        "risk_score",
        "legal_entity_id",
        "rating",
        "payment_terms",
    )
    assert CARRY_COLUMNS["employee"] == ("approval_limit_eur",)
    assert CARRY_COLUMNS["purchase_order"] == ("approved_by_id", "erp_name")
    assert CARRY_COLUMNS["po_item"] == ("quantity", "unit_price_eur", "promised_date")
    assert CARRY_COLUMNS["purchase_requisition"] == ("total_amount_eur", "priority", "department")
    assert CARRY_COLUMNS["goods_receipt"] == ("quantity", "erp_name", "condition")
    assert CARRY_COLUMNS["invoice"] == (
        "supplier_invoice_no",
        "due_date",
        "erp_name",
        "on_hold",
        "hold_comment",
    )
    assert CARRY_COLUMNS["payment"] == ("payment_method",)


def test_link_columns_come_from_the_catalog() -> None:
    linked = {
        (row.object_type, row.name)
        for row in parse_catalog(MIGRATION_SQL)
        if row.datatype.startswith("link:")
    }
    from_builder = {
        (table, column) for table, columns in LINK_COLUMNS.items() for column in columns
    }
    assert from_builder == linked & from_builder
    assert ("purchase_order", "supplier_id") in from_builder
    assert ("invoice", "po_item_id") in from_builder


def test_org_id_is_the_loader_organization() -> None:
    assert ORG_ID == "org.ct.main"


def test_hash_row_equals_ont_hash() -> None:
    row: dict[str, object] = {
        "id": "sup.bpi.vendorID_0001",
        "_src_system": "bpi",
        "_src_record_id": "vendorID_0001",
        "org_id": ORG_ID,
        "vendor_code": "vendorID_0001",
        "name": "Vendor One",
        "blocked_for_invoices": False,
        "contact_email": None,
        "risk_score": Decimal("12.5"),
        "rating": None,
        "payment_terms": "NET30",
    }
    props = {
        "id": row["id"],
        "srcSystem": "bpi",
        "srcRecordId": "vendorID_0001",
        "orgId": ORG_ID,
        "vendorCode": "vendorID_0001",
        "name": "Vendor One",
        "blockedForInvoices": False,
        "contactEmail": None,
        "riskScore": Decimal("12.5"),
        "rating": None,
        "paymentTerms": "NET30",
    }
    assert hash_row("Supplier", row) == ont_hash("Supplier", props)


def test_hash_row_ignores_links_and_bookkeeping() -> None:
    base: dict[str, object] = {
        "id": "emp.bpi.USER_01",
        "_src_system": "bpi",
        "_src_record_id": "USER_01",
        "org_id": ORG_ID,
        "user_code": "USER_01",
        "is_system_actor": False,
        "approval_limit_eur": None,
        "_load_id": "build_ont-20261213T000000Z",
        "_loaded_at": datetime(2026, 12, 13, tzinfo=UTC),
        "_ont_hash": "0" * 64,
    }
    changed = {**base, "_load_id": "other", "_ont_hash": "1" * 64}
    assert hash_row("Employee", base) == hash_row("Employee", changed)


def test_hash_row_covers_scalars() -> None:
    base: dict[str, object] = {
        "id": "inv.bpi.x",
        "_src_system": "bpi",
        "_src_record_id": "x",
        "org_id": ORG_ID,
        "erp_name": None,
        "supplier_invoice_no": None,
        "amount_eur": Decimal("10.00"),
        "outstanding_eur": Decimal("0.00"),
        "status": "PAID",
        "is_return": False,
        "on_hold": False,
        "hold_comment": None,
        "posted_at": datetime(2018, 6, 4, 9, tzinfo=UTC),
        "due_date": date(2018, 7, 4),
    }
    other = {**base, "status": "CANCELLED"}
    assert hash_row("Invoice", base) != hash_row("Invoice", other)


def test_flow_type_map() -> None:
    assert FLOW_TYPE == {
        "3-way match, invoice after GR": "THREE_WAY_INV_AFTER_GR",
        "3-way match, invoice before GR": "THREE_WAY_INV_BEFORE_GR",
        "2-way match": "TWO_WAY",
        "Consignment": "CONSIGNMENT",
    }
    assert flow_type("Consignment") == "CONSIGNMENT"


def test_unknown_flow_type_fails() -> None:
    with pytest.raises(UnknownFlowTypeError, match="Mystery"):
        flow_type("Mystery")
    with pytest.raises(UnknownFlowTypeError):
        flow_type(None)


def test_unknown_flow_types_lists_each_value_once() -> None:
    values = ["Consignment", "Mystery", None, "Mystery", "2-way match"]
    assert unknown_flow_types(values) == ("<NULL>", "Mystery")
    assert unknown_flow_types(FLOW_TYPE) == ()


def test_hash_row_rejects_a_missing_property() -> None:
    with pytest.raises(ValueError, match="missing properties"):
        hash_row("Supplier", {"id": "sup.bpi.x", "_src_system": "bpi", "_src_record_id": "x"})
