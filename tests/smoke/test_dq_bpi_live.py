"""Live checks of the DQ flags on the typed event tables (Phase 3, task 3.7).

The flags never change a source column (CLAUDE.md "keep the dirt"). Every test here rolls back, so
the database keeps no flag changes. The BPI counts need stg.bpi_event filled by stage_xes and run
with CT_BPI_FULL=1; the simulated-log checks need the simulated log loaded (task 3.5).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest

from ct_dataplane.db import connect
from ct_dataplane.dq import load_input
from ct_dataplane.pg import PgExecutor
from ct_loader import dq_bpi
from ct_loader.db import connect_loader

Conn = psycopg.Connection[tuple[object, ...]]
BPI_FULL = os.environ.get("CT_BPI_FULL") == "1"
LOAD_DAY = datetime(2026, 12, 13, tzinfo=UTC)
SOURCE_MD5_SQL = (
    "SELECT md5(string_agg(event_id || ts_raw || event_type "
    "|| coalesce(user_code, '') || _row_hash, "
    "',' ORDER BY event_id)) FROM stg.sim_event"
)


@pytest.fixture
def reader(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _one(conn: Conn, sql: str) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def test_apply_twice_second_updates_0(reader: Conn) -> None:
    dq_bpi.apply(reader, table="sim_event", future_after=dq_bpi.BPI_FUTURE_AFTER)
    second = dq_bpi.apply(reader, table="sim_event", future_after=dq_bpi.BPI_FUTURE_AFTER)
    assert second.updated == 0


def test_source_columns_unchanged(reader: Conn) -> None:
    before = _one(reader, SOURCE_MD5_SQL)
    assert before is not None, "stg.sim_event is empty: run python -m ct_loader.sim_p2p first"
    # A future cut-off that flags many rows: the flags move, the source columns must not.
    dq_bpi.apply(reader, table="sim_event", future_after=datetime(2024, 9, 3, tzinfo=UTC))
    assert _one(reader, SOURCE_MD5_SQL) == before
    dq_bpi.apply(reader, table="sim_event", future_after=LOAD_DAY)


def test_sim_reuse_counts(settings: dict[str, str]) -> None:
    owner = connect(settings)
    try:
        data = load_input(PgExecutor(owner))
    finally:
        owner.rollback()
        owner.close()
    counts = {row.object_type: row.ids_reused for row in data.reuse}
    assert counts == {
        "Invoice": 41,
        "Goods Receipt": 40,
        "Payment": 41,
        "Purchase Order": 30,
    }


@pytest.mark.skipif(not BPI_FULL, reason="gate G3.4: set CT_BPI_FULL=1 with the full BPI load")
def test_gate3_g34_flag_counts(reader: Conn) -> None:
    per_quality = dict(
        _rows(reader, "SELECT ts_quality, count(*) FROM stg.bpi_event GROUP BY ts_quality")
    )
    assert per_quality["PRE_2018"] == 318
    assert (
        _one(
            reader,
            "SELECT count(*) FROM stg.bpi_event WHERE ts_quality = 'PRE_2018' "
            "AND occurred_at >= timestamptz '1948-01-01 00:00:00+00' "
            "AND occurred_at < timestamptz '1949-01-01 00:00:00+00'",
        )
        == 10
    )
    assert per_quality["FUTURE"] == 2
    independent = _one(
        reader,
        "SELECT count(*) FROM stg.bpi_event AS e WHERE ts_quality NOT IN ('PRE_2018', 'FUTURE') "
        "AND EXISTS (SELECT 1 FROM stg.bpi_event AS o WHERE o.case_id = e.case_id "
        "AND o.occurred_at = e.occurred_at AND o.event_id <> e.event_id)",
    )
    assert per_quality["TIED"] == independent
    assert per_quality["TIED"] >= 209_589 - 320


def _rows(conn: Conn, sql: str) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql)
        return [tuple(row) for row in cursor.fetchall()]
