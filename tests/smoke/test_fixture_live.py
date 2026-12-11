"""Live checks of the seeded ontology fixture against the core database (Phase 2, task 2.11).

The module loads the fixture once and times it (under 60 s). The second load must report 0/0/0 and
leave every table unchanged. The fixture hash must match across two processes. The unit checks of
the generator are in dataplane/tests/test_bridge_fixture.py.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass

import psycopg
import pytest

from ct_dataplane.bridge.fixture import (
    COLUMNS,
    COUNTS,
    FK_LINK_COLUMNS,
    LOAD_ID,
    OBJECT_TABLES,
    Fixture,
    LoadReport,
    fixture_hash,
    generate,
    hashed_props,
    load,
)
from ct_dataplane.bridge.ont_hash import ont_hash
from ct_dataplane.bridge.provenance import pascal_case
from ct_dataplane.db import connect

Conn = psycopg.Connection[tuple[object, ...]]
LOAD_LIMIT_SECONDS = 60.0
SAMPLE_STEP = 100  # every 100th row (1%) has its stored _ont_hash recomputed
ERP_TYPES = {
    "purchase_order": "Purchase Order",
    "invoice": "Purchase Invoice",
    "goods_receipt": "Purchase Receipt",
}


@dataclass(frozen=True)
class FirstLoad:
    report: LoadReport
    seconds: float


@pytest.fixture(scope="module")
def first_load(settings: Mapping[str, str]) -> FirstLoad:
    fixture = generate()
    started = time.monotonic()
    with connect(dict(settings)) as conn:
        report = load(conn, fixture)
    return FirstLoad(report=report, seconds=time.monotonic() - started)


def _count(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> int:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    assert row is not None
    return int(row[0])  # type: ignore[call-overload]


def _checksums(settings: Mapping[str, str]) -> dict[str, str]:
    """An md5 of every row of every ont table, in a fixed order: unchanged means no row changed."""
    checksums: dict[str, str] = {}
    with connect(dict(settings)) as conn, conn.cursor() as cur:
        for table in (*OBJECT_TABLES, "external_id"):
            cur.execute(
                f"SELECT md5(coalesce(string_agg(t::text, E'\\n' ORDER BY t::text), '')) "  # noqa: S608
                f"FROM ont.{table} t"
            )
            row = cur.fetchone()
            assert row is not None
            checksums[table] = str(row[0])
    return checksums


def test_the_first_load_finishes_within_a_minute(first_load: FirstLoad) -> None:
    assert first_load.seconds < LOAD_LIMIT_SECONDS, first_load.seconds


def test_a_second_load_changes_nothing(settings: Mapping[str, str], first_load: FirstLoad) -> None:
    before = _checksums(settings)
    with connect(dict(settings)) as conn:
        report = load(conn, generate())
    assert report == LoadReport(inserted=0, updated=0, deleted=0)
    assert _checksums(settings) == before


def test_the_database_holds_the_planned_rows(
    settings: Mapping[str, str], first_load: FirstLoad
) -> None:
    with connect(dict(settings)) as conn:
        for table in OBJECT_TABLES:
            sql = f"SELECT count(*) FROM ont.{table} WHERE _src_system = 'fixture'"  # noqa: S608
            assert _count(conn, sql) == COUNTS[table], table
        external = "SELECT count(*) FROM ont.external_id WHERE _load_id = %s"
        assert _count(conn, external, (LOAD_ID,)) == COUNTS["external_id"]


def _fixture_count(fixture: Fixture, table: str, column: str) -> int:
    index = COLUMNS[table].index(column)
    return sum(1 for row in fixture.rows[table] if row[index] is not None)


def test_every_link_column_has_the_planned_count(
    settings: Mapping[str, str], first_load: FirstLoad
) -> None:
    fixture = generate()
    with connect(dict(settings)) as conn:
        for table in OBJECT_TABLES:
            for column in FK_LINK_COLUMNS[table]:
                sql = (
                    f"SELECT count(*) FROM ont.{table} "  # noqa: S608
                    f"WHERE _src_system = 'fixture' AND {column} IS NOT NULL"
                )
                expected = _fixture_count(fixture, table, column)
                assert _count(conn, sql) == expected, f"{table}.{column}"


def test_stored_hashes_match_a_recomputed_one_percent_sample(
    settings: Mapping[str, str], first_load: FirstLoad
) -> None:
    sampled = 0
    with connect(dict(settings)) as conn, conn.cursor() as cur:
        for table in OBJECT_TABLES:
            names = COLUMNS[table]
            cur.execute(
                f"SELECT {', '.join(names)} FROM ont.{table} "  # noqa: S608
                "WHERE _src_system = 'fixture' ORDER BY id"
            )
            stored = cur.fetchall()
            for index in range(0, len(stored), SAMPLE_STEP):
                row = dict(zip(names, stored[index], strict=True))
                expected = ont_hash(pascal_case(table), hashed_props(table, row))
                assert row["_ont_hash"] == expected, (table, row["id"])
                sampled += 1
    assert sampled >= 100


def test_every_erp_name_has_its_external_id(
    settings: Mapping[str, str], first_load: FirstLoad
) -> None:
    with connect(dict(settings)) as conn:
        for table, external_type in ERP_TYPES.items():
            sql = (
                f"SELECT count(*) FROM ont.{table} o "  # noqa: S608
                "WHERE o._src_system = 'fixture' AND o.erp_name IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM ont.external_id x "
                "WHERE x.object_key = o.id AND x.system = 'erpnext' "
                "AND x.external_type = %s AND x.external_name = o.erp_name)"
            )
            assert _count(conn, sql, (external_type,)) == 0, table


def test_the_fixture_hash_is_the_same_in_two_processes() -> None:
    hashes = [
        subprocess.run(
            [sys.executable, "-m", "ct_dataplane.bridge.fixture", "hash"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for _ in range(2)
    ]
    assert hashes[0] == hashes[1] == fixture_hash(generate())


def test_the_app_login_reaches_the_fixture_only_through_ct_bridge(
    settings: Mapping[str, str],
) -> None:
    # ct_bridge is read-only (migration 0006). This only checks the fixture is readable by it.
    user = settings.get("PG_APP_USER", "ct_app")
    password = settings.get("PG_APP_PASSWORD", "")
    if not password:
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=user,
        password=password,
        connect_timeout=10,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET ROLE ct_bridge")
            cur.execute("SELECT count(*) FROM ont.invoice WHERE _src_system = 'fixture'")
            row = cur.fetchone()
            assert row is not None
            assert row[0] == COUNTS["invoice"]
    finally:
        conn.rollback()
        conn.close()
