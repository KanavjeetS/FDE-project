"""Unit tests for the builder's Python steps, with a fake cursor (Phase 3, task 3.8).

The statements themselves run in the live tests (tests/smoke/test_build_ont_live.py).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ct_loader.build_ont.links import build_event_object
from ct_loader.build_ont.run import (
    _check_flow_types,
    _check_names,
    _row,
    payment_without_invoice,
    run,
)
from ct_loader.build_ont.types import COLUMNS, UnknownFlowTypeError
from ct_loader.runlog import TableCounts
from ct_loader.upsert import ORG_ID, hash_row

LOADED = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)


class FakeCursor:
    """Records the statements; returns scripted rows from fetchone and fetchall."""

    def __init__(
        self,
        one: tuple[object, ...] | None = None,
        all_rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        self.statements: list[tuple[str, object]] = []
        self.one = one
        self.all_rows = all_rows or []

    def execute(self, sql: str, params: object = None) -> None:
        self.statements.append((sql, params))

    def fetchone(self) -> tuple[object, ...] | None:
        return self.one

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.all_rows


def test_row_adds_the_hash_and_bookkeeping_in_column_order() -> None:
    values: dict[str, Any] = {
        "id": "sup.bpi.vendorID_0001",
        "_src_system": "bpi",
        "_src_record_id": "vendorID_0001",
        "org_id": ORG_ID,
        "vendor_code": "vendorID_0001",
        "name": "Vendor One",
        "blocked_for_invoices": False,
        "contact_email": None,
        "risk_score": None,
        "legal_entity_id": None,
        "rating": None,
        "payment_terms": None,
    }
    row = _row("supplier", dict(values), "build_ont-x", LOADED, COLUMNS["supplier"])
    assert len(row) == len(COLUMNS["supplier"])
    named = dict(zip(COLUMNS["supplier"], row, strict=True))
    assert named["_load_id"] == "build_ont-x"
    assert named["_loaded_at"] == LOADED
    assert named["_ont_hash"] == hash_row("Supplier", values)


def test_check_names_accepts_the_select_list() -> None:
    names = [
        column
        for column in COLUMNS["employee"]
        if column not in {"_ont_hash", "_load_id", "_loaded_at"}
    ]
    _check_names("employee", names)


def test_check_names_rejects_a_missing_or_repeated_column() -> None:
    names = [
        column
        for column in COLUMNS["employee"]
        if column not in {"_ont_hash", "_load_id", "_loaded_at", "user_code"}
    ]
    with pytest.raises(RuntimeError, match="user_code"):
        _check_names("employee", names)
    with pytest.raises(RuntimeError, match="repeated"):
        _check_names("employee", [*names, names[0]])


def test_flow_check_lists_the_unknown_values() -> None:
    cursor = FakeCursor(all_rows=[("Consignment",), ("Mystery",)])
    with pytest.raises(UnknownFlowTypeError, match="Mystery"):
        _check_flow_types(cursor)  # type: ignore[arg-type]


def test_flow_check_passes_when_every_value_is_mapped() -> None:
    cursor = FakeCursor(all_rows=[("Consignment",), ("2-way match",)])
    _check_flow_types(cursor)  # type: ignore[arg-type]


def test_event_object_counts_candidates_and_inserts() -> None:
    cursor = FakeCursor(one=(42, 40))
    counts = build_event_object(
        cursor,  # type: ignore[arg-type]
        load_id="build_ont-x",
        loaded_at=LOADED,
    )
    assert counts == TableCounts(inserted=40, updated=0, unchanged=2, stale=0)
    _, params = cursor.statements[0]
    assert params == {"load_id": "build_ont-x", "loaded_at": LOADED}


def test_payment_without_invoice_reads_the_context_table() -> None:
    cursor = FakeCursor(one=(1,))
    assert payment_without_invoice(cursor) == 1  # type: ignore[arg-type]
    assert "ctx_payment" in cursor.statements[0][0]


def test_run_refuses_an_unknown_table_before_touching_the_database() -> None:
    class ExplodingConnection:
        def cursor(self) -> None:
            raise AssertionError("no database access expected")

    with pytest.raises(ValueError, match="unknown table"):
        run(
            ExplodingConnection(),  # type: ignore[arg-type]
            load_id="x",
            loaded_at=LOADED,
            tables=("nope",),
        )
