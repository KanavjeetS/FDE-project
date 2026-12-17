"""Live check of the BPI ontology builder (Phase 3, task 3.8).

The fixture tests stage loader/tests/fixtures/bpi_build.xes, apply the DQ flags and build. build_ont
rebuilds every BPI row of stg, so the fixture tests run only on a database that holds nothing but
the fixture (a scratch database: set PG_DB to it). On the full BPI load they skip, with the reason.
Their writes touch only `_src_system = 'bpi'` rows; the Phase 2 `fixture` rows are never changed.

The gate tests need the full file loaded with stage_xes and dq_bpi, and run only with CT_BPI_FULL=1.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ct_dataplane.db import connect as connect_owner
from ct_loader.build_ont.run import payment_without_invoice, run
from ct_loader.build_ont.types import TABLE_ORDER
from ct_loader.db import connect_loader, new_load_id
from ct_loader.dq_bpi import BPI_FUTURE_AFTER
from ct_loader.dq_bpi import apply as dq_apply
from ct_loader.runlog import TableCounts
from ct_loader.stage_xes import stage

Conn = psycopg.Connection[tuple[object, ...]]
NOW = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
FIXTURE_CASES = ("4500000101_00010", "4500000101_00020", "4500000102_00010")
FULL = pytest.mark.skipif(
    os.environ.get("CT_BPI_FULL") != "1", reason="full BPI load: set CT_BPI_FULL=1"
)
# Deletion order keeps every foreign key satisfied (children first).
BPI_TABLES = (
    "ont.event_object",
    "ont.payment",
    "ont.invoice",
    "ont.goods_receipt",
    "ont.purchase_requisition",
    "ont.process_event",
    "ont.po_item",
    "ont.purchase_order",
    "ont.material",
    "ont.employee",
    "ont.supplier",
)


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def _rows(conn: Conn, sql: str) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql)
        return list(cursor.fetchall())


@pytest.fixture
def owner(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_owner(settings)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def loader(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _wipe_bpi(owner: Conn) -> None:
    with owner.cursor() as cursor:
        for table in BPI_TABLES:
            cursor.execute(f"DELETE FROM {table} WHERE _src_system = 'bpi'")  # noqa: S608
        cursor.execute("DELETE FROM stg.bpi_event")
        cursor.execute("DELETE FROM stg.bpi_case")
    owner.commit()


@pytest.fixture
def scratch(owner: Conn) -> Iterator[Conn]:
    """Skip unless stg holds only the fixture's cases; empty the BPI rows around the test."""
    outside = _one(
        owner,
        "SELECT count(*) FROM stg.bpi_case WHERE case_id <> ALL(%s)",
        (list(FIXTURE_CASES),),
    )
    if outside:
        pytest.skip(
            "stg holds the full BPI load: run on a scratch database (PG_DB) with only the fixture"
        )
    _wipe_bpi(owner)
    yield owner
    _wipe_bpi(owner)


@pytest.fixture
def fixture_file(repo_root: Path) -> Path:
    return repo_root / "loader" / "tests" / "fixtures" / "bpi_build.xes"


@pytest.fixture
def built(scratch: Conn, loader: Conn, fixture_file: Path) -> dict[str, TableCounts]:
    stage(loader, fixture_file, load_id=new_load_id("stage_xes", NOW), loaded_at=NOW)
    dq_apply(loader, table="bpi_event", future_after=BPI_FUTURE_AFTER)
    loader.commit()
    return run(loader, load_id=new_load_id("build_ont", NOW), loaded_at=NOW)


def _triples(result: dict[str, TableCounts]) -> dict[str, tuple[int, int, int]]:
    return {table: (c.inserted, c.updated, c.unchanged) for table, c in result.items()}


def test_counts_on_fixture(built: dict[str, TableCounts]) -> None:
    triples = _triples(built)
    # ensure_org: the one organization row is inserted here, or already there (migration seed).
    org_inserted, org_updated, org_unchanged = triples.pop("ont.organization")
    assert org_inserted + org_unchanged == 1
    assert org_updated == 0
    assert triples == {
        "ont.supplier": (2, 0, 0),
        "ont.employee": (4, 0, 0),
        "ont.material": (2, 0, 0),
        "ont.purchase_order": (2, 0, 0),
        "ont.po_item": (3, 0, 0),
        "ont.purchase_requisition": (1, 0, 0),
        "ont.goods_receipt": (2, 0, 0),
        "ont.invoice": (2, 0, 0),
        "ont.payment": (1, 0, 0),
        "ont.process_event": (12, 0, 0),
        "ont.event_object": (42, 0, 0),
    }
    assert [table for table in built] == [f"ont.{table}" for table in TABLE_ORDER]
    assert all(count.stale == 0 for count in built.values())


def test_po_b_cancelled(built: dict[str, TableCounts], scratch: Conn) -> None:
    assert (
        _one(scratch, "SELECT status FROM ont.purchase_order WHERE document_no = '4500000102'")
        == "CANCELLED"
    )
    assert (
        _one(scratch, "SELECT status FROM ont.purchase_order WHERE document_no = '4500000101'")
        == "APPROVED"
    )
    total = _one(
        scratch, "SELECT grand_total_eur FROM ont.purchase_order WHERE document_no = '4500000101'"
    )
    assert total == 1500


def test_cancelled_invoice_not_paid(built: dict[str, TableCounts], scratch: Conn) -> None:
    statuses = _rows(
        scratch,
        "SELECT status, outstanding_eur FROM ont.invoice "
        "WHERE _src_system = 'bpi' ORDER BY posted_at",
    )
    assert statuses == [("CANCELLED", 0), ("PAID", 0)]
    paid_by = _one(scratch, "SELECT invoice_id FROM ont.payment WHERE _src_system = 'bpi'")
    assert paid_by == "inv.bpi.4500000101_00010.0006"


def test_payment_without_invoice_counted(built: dict[str, TableCounts], loader: Conn) -> None:
    with loader.cursor() as cursor:
        assert payment_without_invoice(cursor) == 1
    assert built["ont.payment"].inserted == 1


def test_every_event_has_event_object(built: dict[str, TableCounts], scratch: Conn) -> None:
    missing = _one(
        scratch,
        "SELECT count(*) FROM ont.process_event AS e WHERE e._src_system = 'bpi' AND NOT EXISTS "
        "(SELECT 1 FROM ont.event_object AS o WHERE o.event_id = e.id)",
    )
    assert missing == 0


def test_provenance_columns_not_null(built: dict[str, TableCounts], scratch: Conn) -> None:
    for table in TABLE_ORDER:
        if table == "event_object":
            continue
        nulls = _one(
            scratch,
            f"SELECT count(*) FROM ont.{table} WHERE _src_system = 'bpi' AND "  # noqa: S608
            "(_src_record_id IS NULL OR _load_id IS NULL OR _loaded_at IS NULL)",
        )
        assert nulls == 0, table


def test_rerun_is_noop(built: dict[str, TableCounts], scratch: Conn, loader: Conn) -> None:
    later = NOW + timedelta(seconds=1)
    second = run(loader, load_id=new_load_id("build_ont", later), loaded_at=later)
    for table, count in second.items():
        assert count.inserted == 0 and count.updated == 0, table
    loads = _one(
        scratch,
        "SELECT count(DISTINCT _load_id) FROM ont.process_event WHERE _src_system = 'bpi'",
    )
    assert loads == 1


def test_carried_column_survives_rerun(
    built: dict[str, TableCounts], scratch: Conn, loader: Conn, owner: Conn
) -> None:
    with owner.cursor() as cursor:
        cursor.execute("UPDATE ont.po_item SET quantity = 7 WHERE id = 'poi.bpi.4500000101_00010'")
    owner.commit()
    later = NOW + timedelta(seconds=1)
    # The carried value is an input of _ont_hash, so the first re-run writes it into that one row.
    second = run(loader, load_id=new_load_id("build_ont", later), loaded_at=later)
    assert second["ont.po_item"].updated == 1
    quantity = _one(
        scratch, "SELECT quantity FROM ont.po_item WHERE id = 'poi.bpi.4500000101_00010'"
    )
    assert quantity == 7
    # Once it is in the row, the next re-run changes nothing and the value is still there.
    third = run(loader, load_id=new_load_id("build_ont", later), loaded_at=later)
    assert third["ont.po_item"].updated == 0
    assert (
        _one(scratch, "SELECT quantity FROM ont.po_item WHERE id = 'poi.bpi.4500000101_00010'") == 7
    )


def test_source_change_updates_only_that_row(
    built: dict[str, TableCounts], loader: Conn, owner: Conn
) -> None:
    with owner.cursor() as cursor:
        cursor.execute(
            "UPDATE stg.bpi_event SET user_code = 'USER_03' "
            "WHERE event_id = '4500000101_00020.0003'"
        )
    owner.commit()
    later = NOW + timedelta(seconds=1)
    second = run(loader, load_id=new_load_id("build_ont", later), loaded_at=later)
    assert second["ont.process_event"].updated == 1
    assert second["ont.event_object"].inserted == 0
    for table in (
        "ont.supplier",
        "ont.purchase_order",
        "ont.po_item",
        "ont.invoice",
        "ont.payment",
    ):
        assert second[table].updated == 0, table


@FULL
def test_gate3_g33_counts(owner: Conn) -> None:
    assert (
        _one(owner, "SELECT count(*) FROM ont.process_event WHERE _src_system = 'bpi'") == 1_595_923
    )
    assert _one(owner, "SELECT count(*) FROM ont.po_item WHERE _src_system = 'bpi'") == 251_734
    assert (
        _one(owner, "SELECT count(*) FROM ont.purchase_order WHERE _src_system = 'bpi'") == 76_349
    )
    assert _one(owner, "SELECT count(*) FROM ont.employee WHERE _src_system = 'bpi'") == 628
    assert (
        _one(
            owner, "SELECT count(*) FROM ont.employee WHERE _src_system = 'bpi' AND is_system_actor"
        )
        == 20
    )
    assert _one(owner, "SELECT count(*) FROM ont.supplier WHERE _src_system = 'bpi'") == 1_975
    assert (
        _one(
            owner,
            "SELECT count(*) FROM ont.process_event e WHERE e._src_system = 'bpi' AND NOT EXISTS "
            "(SELECT 1 FROM ont.event_object o WHERE o.event_id = e.id)",
        )
        == 0
    )


@FULL
def test_gate3_g34_ont_equals_stg(owner: Conn) -> None:
    stg: dict[object, object] = {
        row[0]: row[1]
        for row in _rows(owner, "SELECT ts_quality, count(*) FROM stg.bpi_event GROUP BY 1")
    }
    ont: dict[object, object] = {
        row[0]: row[1]
        for row in _rows(
            owner,
            "SELECT ts_quality, count(*) FROM ont.process_event "
            "WHERE _src_system = 'bpi' GROUP BY 1",
        )
    }
    assert ont == stg
    assert ont["PRE_2018"] == 318
    assert ont["FUTURE"] == 2


@FULL
def test_gate3_g35_catalog(owner: Conn) -> None:
    columns = _rows(
        owner,
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'ont' AND table_name <> 'property'",
    )
    catalog: dict[tuple[str, str], tuple[int, bool]] = {
        (str(row[0]), str(row[1])): (int(str(row[2])), bool(row[3]))
        for row in _rows(
            owner,
            "SELECT object_type, name, count(*), bool_and(source_field IS NOT NULL) "
            "FROM ont.property GROUP BY 1, 2",
        )
    }
    for table, column in columns:
        count, sourced = catalog[(str(table), str(column))]
        assert count == 1, (table, column)
        assert sourced, (table, column)


@FULL
def test_gate3_g38_rerun_noop(loader: Conn) -> None:
    later = datetime.now(UTC)
    second = run(loader, load_id=new_load_id("build_ont", later), loaded_at=later)
    for table, count in second.items():
        assert count.inserted == 0 and count.updated == 0, table


@FULL
def test_gate3_build_time_recorded(owner: Conn) -> None:
    row = _rows(
        owner,
        "SELECT status, finished_at - started_at FROM ops.load_run "
        "WHERE step = 'build_ont' ORDER BY started_at DESC LIMIT 1",
    )
    assert row
    assert row[0][0] == "ok"
    assert row[0][1] is not None
