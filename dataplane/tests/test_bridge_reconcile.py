"""Unit tests of the reconciliation and the write-back rule (Phase 2, task 2.17; spec 2.8-2.9).

U31-U32 are the comparison cases; the rest cover the hold-back helper and the open-foundry adapter.

No database: the open-foundry adapter is tested against a recording connection, and the comparison
functions against hand-built rows in the shapes the reconciliation reads (ont: ontHash + the hashed
properties; open-foundry: deleted, ontHash + the requested properties).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from bridge_fakes import FakeOfConnection, FakeOntReader

from ct_dataplane.bridge.fixture import hashed_props
from ct_dataplane.bridge.mapping import WRITE_BACK, hold_back_fields
from ct_dataplane.bridge.reconcile import (
    LinkReport,
    PgOfRows,
    ReconcileAccessError,
    Report,
    TupleReport,
    TypeReport,
    column_of,
    compare_links,
    compare_objects,
    of_table,
)

ONT = FakeOntReader.from_fixture()


def _row(table: str, index: int = 0) -> dict[str, object]:
    return dict(next(row for i, row in enumerate(ONT.objects(table)) if i == index))


def ont_shape(table: str, row: dict[str, object]) -> dict[str, object]:
    return {"ontHash": row["_ont_hash"], **hashed_props(table, row)}


def of_shape(table: str, row: dict[str, object], **changes: object) -> dict[str, object]:
    return {"deleted": False, "ontHash": row["_ont_hash"], **hashed_props(table, row), **changes}


def problems(report: TypeReport) -> dict[str, int]:
    fields = (
        "missing",
        "orphaned",
        "soft_deleted",
        "hash_mismatch",
        "value_drift",
        "pending_write_back",
        "held_back",
    )
    return {name: getattr(report, name) for name in fields if getattr(report, name)}


def compare_one(
    type_name: str,
    table: str,
    ont_row: dict[str, object],
    of_row: dict[str, object] | None,
) -> TypeReport:
    ont_rows = {str(ont_row["id"]): ont_shape(table, ont_row)}
    of_rows = {} if of_row is None else {str(ont_row["id"]): of_row}
    return compare_objects(type_name, ont_rows, of_rows)


# --- U31: compare_objects ------------------------------------------------------------------


def test_u31_identical_rows_are_clean() -> None:
    row = _row("supplier")
    report = compare_one("Supplier", "supplier", row, of_shape("supplier", row))
    assert problems(report) == {}
    assert (report.ont, report.of_live) == (1, 1)


def test_u31_a_row_absent_from_open_foundry_is_missing() -> None:
    report = compare_one("Supplier", "supplier", _row("supplier"), None)
    assert problems(report) == {"missing": 1}


def test_u31_a_live_row_absent_from_ont_is_orphaned() -> None:
    row = _row("supplier")
    report = compare_objects(
        "Supplier",
        {},
        {str(row["id"]): of_shape("supplier", row)},
    )
    assert problems(report) == {"orphaned": 1}


def test_u31_a_soft_deleted_open_foundry_row_is_soft_deleted() -> None:
    row = _row("supplier")
    report = compare_one("Supplier", "supplier", row, of_shape("supplier", row, deleted=True))
    assert problems(report) == {"soft_deleted": 1}


def test_u31_a_stale_stored_hash_with_equal_values_is_a_hash_mismatch() -> None:
    row = _row("supplier")
    report = compare_one("Supplier", "supplier", row, of_shape("supplier", row, ontHash="0" * 64))
    assert problems(report) == {"hash_mismatch": 1}


def test_u31_a_changed_value_with_the_same_stored_hash_is_value_drift() -> None:
    row = _row("supplier")
    report = compare_one("Supplier", "supplier", row, of_shape("supplier", row, name="Other"))
    assert problems(report) == {"value_drift": 1}


def test_u31_an_action_value_with_the_same_stored_hash_is_pending_write_back() -> None:
    row = _row("invoice")
    report = compare_one(
        "Invoice", "invoice", row, of_shape("invoice", row, onHold=not row["on_hold"])
    )
    assert problems(report) == {"pending_write_back": 1}


def test_u31_an_action_value_with_a_moved_ont_hash_is_held_back() -> None:
    row = _row("invoice")
    of_row = of_shape("invoice", row, onHold=not row["on_hold"], ontHash="0" * 64)
    report = compare_one("Invoice", "invoice", row, of_row)
    assert problems(report) == {"held_back": 1}


def test_u31_an_unbridged_source_change_on_a_write_back_field_is_value_drift() -> None:
    # ont changed the PO status (a new ont hash); open-foundry is untouched, so no action did it
    row = _row("purchase_order")
    key = str(row["id"])
    other = "APPROVED" if row["status"] != "APPROVED" else "CLOSED"
    ont_row = {**ont_shape("purchase_order", row), "status": other, "ontHash": "f" * 64}
    report = compare_objects(
        "PurchaseOrder", {key: ont_row}, {key: of_shape("purchase_order", row)}
    )
    assert problems(report) == {"value_drift": 1}


def test_u31_a_value_that_cannot_be_canonicalised_is_a_difference_not_a_crash() -> None:
    row = _row("invoice")
    key = str(row["id"])
    of_row = of_shape("invoice", row, amountEur="n/a")  # a Float that is not a number
    report = compare_objects("Invoice", {key: ont_shape("invoice", row)}, {key: of_row})
    assert problems(report) == {"value_drift": 1}


def test_u31_a_double_equals_the_decimal_with_two_places() -> None:
    row = _row("invoice")
    row["amount_eur"] = Decimal("1250.10")
    rehash_row = {**ont_shape("invoice", row)}
    of_row = {**of_shape("invoice", row), "amountEur": 1250.1}
    report = compare_objects("Invoice", {str(row["id"]): rehash_row}, {str(row["id"]): of_row})
    assert problems(report) == {}


def test_u31_the_same_instant_in_two_offsets_is_equal() -> None:
    row = _row("invoice")
    row["posted_at"] = datetime(2026, 12, 9, 0, 0, tzinfo=UTC)
    of_row = {
        **of_shape("invoice", row),
        "postedAt": datetime(2026, 12, 9, 1, 0, tzinfo=timezone(timedelta(hours=1))),
    }
    report = compare_objects(
        "Invoice",
        {str(row["id"]): ont_shape("invoice", row)},
        {str(row["id"]): of_row},
    )
    assert problems(report) == {}


# --- U32: links and the report ------------------------------------------------------------------


def test_u32_link_pairs_are_compared_as_sets() -> None:
    assert compare_links("ChildOf", {("a", "b")}, {("a", "b")}).missing == 0
    missing = compare_links("ChildOf", {("a", "b")}, set())
    assert (missing.missing, missing.orphaned) == (1, 0)
    orphaned = compare_links("ChildOf", set(), {("x", "y")})
    assert (orphaned.missing, orphaned.orphaned) == (0, 1)


def _report(**overrides: Any) -> Report:
    base_type = TypeReport(
        name="Invoice",
        ont=1,
        of_live=1,
        missing=0,
        orphaned=0,
        soft_deleted=0,
        hash_mismatch=0,
        value_drift=0,
        pending_write_back=0,
        held_back=0,
    )
    types = (overrides.pop("type", base_type),)
    links = (LinkReport(name="Pays", ont=1, of_live=1, missing=0, orphaned=0),)
    tuples = TupleReport(desired=1, existing=1, missing=0, extra=0)
    return Report(types=types, links=links, tuples=overrides.pop("tuples", tuples))


def test_u32_pending_and_held_rows_never_make_the_report_unclean() -> None:
    held = TypeReport(
        name="Invoice",
        ont=1,
        of_live=1,
        missing=0,
        orphaned=0,
        soft_deleted=0,
        hash_mismatch=0,
        value_drift=0,
        pending_write_back=3,
        held_back=2,
    )
    assert _report(type=held).clean


@pytest.mark.parametrize(
    "field",
    ["missing", "orphaned", "soft_deleted", "hash_mismatch", "value_drift"],
)
def test_u32_each_failing_type_count_makes_the_report_unclean(field: str) -> None:
    values = {
        "name": "Invoice",
        "ont": 1,
        "of_live": 1,
        "missing": 0,
        "orphaned": 0,
        "soft_deleted": 0,
        "hash_mismatch": 0,
        "value_drift": 0,
        "pending_write_back": 0,
        "held_back": 0,
    }
    values[field] = 1
    assert not _report(type=TypeReport(**values)).clean  # type: ignore[arg-type]


def test_u32_a_link_or_tuple_mismatch_makes_the_report_unclean() -> None:
    link_bad = Report(
        types=(),
        links=(LinkReport(name="Pays", ont=1, of_live=2, missing=0, orphaned=1),),
        tuples=TupleReport(desired=1, existing=1, missing=0, extra=0),
    )
    assert not link_bad.clean
    assert not _report(tuples=TupleReport(desired=2, existing=1, missing=1, extra=0)).clean
    assert not _report(tuples=TupleReport(desired=1, existing=2, missing=0, extra=1)).clean


# --- the write-back rule (spec 2.8) -------------------------------------------------------------


def test_hold_back_fields_holds_only_a_moved_row_whose_action_value_differs() -> None:
    row = _row("invoice")
    key = str(row["id"])
    props = hashed_props("invoice", row)
    new_hash = "f" * 64
    # an action set onHold: the open-foundry values no longer hash to the stored ontHash
    differs = of_shape("invoice", row, onHold=not row["on_hold"])
    assert hold_back_fields("Invoice", key, props, new_hash, differs) == ("onHold",)
    # the same hash: the route would answer unchanged, nothing is overwritten
    assert hold_back_fields("Invoice", key, props, row["_ont_hash"], differs) == ()
    # first load: no open-foundry row yet
    assert hold_back_fields("Invoice", key, props, new_hash, None) == ()
    # a soft-deleted row is revived, not held
    deleted = {**differs, "deleted": True}
    assert hold_back_fields("Invoice", key, props, new_hash, deleted) == ()
    # the values agree and no action touched the row: nothing to hold
    agrees = of_shape("invoice", row)
    assert hold_back_fields("Invoice", key, props, new_hash, agrees) == ()


def test_hold_back_fields_uses_the_purchase_order_status() -> None:
    assert WRITE_BACK["PurchaseOrder"] == ("status",)
    order = _row("purchase_order")
    key = str(order["id"])
    props = hashed_props("purchase_order", order)
    other = "APPROVED" if order["status"] != "APPROVED" else "CLOSED"
    # an action changed the status in open-foundry (the stored ontHash is the old one)
    action = of_shape("purchase_order", order, status=other)
    assert hold_back_fields("PurchaseOrder", key, props, "f" * 64, action) == ("status",)


def test_a_source_change_with_an_untouched_open_foundry_row_is_not_held() -> None:
    # the ERP changed the PO status (new ont hash); open-foundry holds what was sent, untouched
    order = _row("purchase_order")
    other = "APPROVED" if order["status"] != "APPROVED" else "CLOSED"
    props = {**hashed_props("purchase_order", order), "status": other}
    untouched = of_shape("purchase_order", order)
    key = str(order["id"])
    assert hold_back_fields("PurchaseOrder", key, props, "f" * 64, untouched) == ()
    # ont released an invoice hold; open-foundry still shows the hold and no action changed it
    invoice = next(row for row in ONT.objects("invoice") if row["on_hold"])
    released = {**hashed_props("invoice", invoice), "onHold": False}
    untouched_invoice = of_shape("invoice", invoice)
    invoice_key = str(invoice["id"])
    assert hold_back_fields("Invoice", invoice_key, released, "f" * 64, untouched_invoice) == ()


def test_a_value_that_cannot_be_canonicalised_on_a_write_back_field_is_held() -> None:
    # open-foundry holds a text where the onHold Boolean belongs: its values cannot be hashed,
    # so the row counts as changed by an action (the safe side) and the difference holds it back
    row = _row("invoice")
    key = str(row["id"])
    of_row = of_shape("invoice", row, onHold="maybe", ontHash="0" * 64)
    props = hashed_props("invoice", row)
    assert hold_back_fields("Invoice", key, props, "f" * 64, of_row) == ("onHold",)


def test_a_type_without_write_back_fields_is_never_held() -> None:
    row = _row("supplier")
    key = str(row["id"])
    of_row = of_shape("supplier", row, name="Other")
    assert hold_back_fields("Supplier", key, hashed_props("supplier", row), "f" * 64, of_row) == ()


# --- the open-foundry adapter (spec 2.9, R3) ----------------------------------------------------


def test_names_follow_the_storage_snake_case_rule() -> None:
    assert of_table("Invoice") == "invoice"
    assert of_table("PoItem") == "po_item"
    assert of_table("ChildOf") == "child_of"
    assert column_of("id") == "_id"
    assert column_of("srcRecordId") == "src_record_id"
    assert column_of("ontHash") == "ont_hash"
    assert column_of("holdComment") == "hold_comment"


def test_the_objects_query_reads_live_rows_of_one_tenant_only() -> None:
    conn = FakeOfConnection(
        {"invoice": [("inv.fixture.000001", False, "a" * 64, True, "bridge test")]}
    )
    rows = PgOfRows(conn, "ct").objects("Invoice", ("onHold", "holdComment"))
    assert rows == {
        "inv.fixture.000001": {
            "deleted": False,
            "ontHash": "a" * 64,
            "onHold": True,
            "holdComment": "bridge test",
        }
    }
    text, params = conn.statements[-1]
    assert 'public."invoice"' in text
    assert '"_tenant_id" = %s' in text
    assert '"on_hold"' in text and '"hold_comment"' in text
    assert params == ("ct",)


def test_the_pairs_query_reads_live_links_of_one_tenant_only() -> None:
    conn = FakeOfConnection({"child_of": [("le.a", "le.b")]})
    assert PgOfRows(conn, "ct").pairs("ChildOf") == {("le.a", "le.b")}
    text, params = conn.statements[-1]
    assert 'public."child_of"' in text
    assert '"_deleted_at" IS NULL' in text
    assert params == ("ct",)


def test_a_refused_read_names_the_table_and_not_the_password() -> None:
    conn = FakeOfConnection(fail_tables=["invoice"])
    with pytest.raises(ReconcileAccessError) as caught:
        PgOfRows(conn, "ct").objects("Invoice", ("onHold",))
    assert "invoice" in str(caught.value)
    assert "RECON" not in str(caught.value)
