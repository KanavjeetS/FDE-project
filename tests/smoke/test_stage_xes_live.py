"""Live check of the streaming XES stager (Phase 3, task 3.4).

The fixture tests stage a copy of loader/tests/fixtures/bpi_mini.xes whose case ids carry a `smoke-`
prefix, so they never touch the rows of the real file. The fixture's rows are deleted before and
after each test (the test's own stg rows, nothing else). The gate tests need the full file staged
by `python -m ct_loader.stage_xes` and run only with CT_BPI_FULL=1.
"""

from __future__ import annotations

import os
import resource
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ct_dataplane.db import connect as connect_owner
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts
from ct_loader.stage_xes import stage

Conn = psycopg.Connection[tuple[object, ...]]
NOW = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
CASE_IDS = ("4500000001_00010", "4500000001_00020", "4500000002_00010")
FULL = pytest.mark.skipif(
    os.environ.get("CT_BPI_FULL") != "1", reason="full BPI file: set CT_BPI_FULL=1"
)


@pytest.fixture
def fixture_file(repo_root: Path) -> Path:
    return repo_root / "loader" / "tests" / "fixtures" / "bpi_mini.xes"


@pytest.fixture
def loader(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def owner(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_owner(settings)
    try:
        yield conn
    finally:
        conn.close()


def _delete_smoke_rows(owner: Conn) -> None:
    with owner.cursor() as cursor:
        cursor.execute("DELETE FROM stg.bpi_event WHERE case_id LIKE 'smoke-%'")
        cursor.execute("DELETE FROM stg.bpi_case WHERE case_id LIKE 'smoke-%'")
    owner.commit()


@pytest.fixture
def smoke_rows(owner: Conn) -> Iterator[None]:
    _delete_smoke_rows(owner)
    yield
    _delete_smoke_rows(owner)


def _copy(source: Path, target: Path, *, edit_user: bool = False) -> Path:
    text = source.read_text(encoding="utf-8")
    for case in CASE_IDS:
        text = text.replace(f'value="{case}"', f'value="smoke-{case}"')
    if edit_user:
        text = text.replace('value="batch_01"', 'value="batch_09"')
    target.write_text(text, encoding="utf-8")
    return target


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def _triple(counts: TableCounts) -> tuple[int, int, int]:
    return (counts.inserted, counts.updated, counts.unchanged)


def test_stage_then_restage_is_noop(
    loader: Conn, fixture_file: Path, smoke_rows: None, tmp_path: Path
) -> None:
    source = _copy(fixture_file, tmp_path / "smoke.xes")
    first_id = new_load_id("stage_xes", NOW)
    first = stage(loader, source, load_id=first_id, loaded_at=NOW)
    assert _triple(first["stg.bpi_case"]) == (3, 0, 0)
    assert _triple(first["stg.bpi_event"]) == (11, 0, 0)

    later = NOW + timedelta(seconds=1)
    second = stage(loader, source, load_id=new_load_id("stage_xes", later), loaded_at=later)
    assert _triple(second["stg.bpi_case"]) == (0, 0, 3)
    assert _triple(second["stg.bpi_event"]) == (0, 0, 11)
    assert (
        _one(
            loader,
            "SELECT count(DISTINCT _load_id) FROM stg.bpi_event "
            "WHERE starts_with(case_id, 'smoke-')",
        )
        == 1
    )
    assert (
        _one(
            loader,
            "SELECT min(_load_id) FROM stg.bpi_event WHERE starts_with(case_id, 'smoke-')",
        )
        == first_id
    )


def test_changed_value_updates_one_row(
    loader: Conn, owner: Conn, fixture_file: Path, smoke_rows: None, tmp_path: Path
) -> None:
    source = _copy(fixture_file, tmp_path / "smoke.xes")
    stage(loader, source, load_id=new_load_id("stage_xes", NOW), loaded_at=NOW)
    with owner.cursor() as cursor:
        cursor.execute(
            "UPDATE stg.bpi_event SET ts_quality = 'PRE_2018' WHERE event_id = %s",
            ("smoke-4500000002_00010.0002",),
        )
    owner.commit()

    edited = _copy(fixture_file, tmp_path / "edited.xes", edit_user=True)
    later = NOW + timedelta(seconds=1)
    counts = stage(loader, edited, load_id=new_load_id("stage_xes", later), loaded_at=later)
    assert _triple(counts["stg.bpi_event"]) == (0, 1, 10)
    assert _triple(counts["stg.bpi_case"]) == (0, 0, 3)
    row = _one(
        loader,
        "SELECT user_code || ' ' || ts_quality FROM stg.bpi_event WHERE event_id = %s",
        ("smoke-4500000002_00010.0002",),
    )
    assert row == "batch_09 PRE_2018"


@FULL
def test_gate3_g31_counts(loader: Conn) -> None:
    assert _one(loader, "SELECT count(*) FROM stg.bpi_event") == 1_595_923
    assert _one(loader, "SELECT count(DISTINCT case_id) FROM stg.bpi_event") == 251_734
    assert _one(loader, "SELECT count(*) FROM stg.bpi_case") == 251_734
    assert (
        _one(loader, "SELECT count(DISTINCT (company, purchasing_document)) FROM stg.bpi_case")
        == 76_349
    )
    assert _one(loader, "SELECT count(DISTINCT vendor) FROM stg.bpi_case") == 1_975
    assert _one(loader, "SELECT count(DISTINCT user_code) FROM stg.bpi_event") == 628
    assert _one(loader, "SELECT count(DISTINCT activity) FROM stg.bpi_event") == 42


@FULL
def test_gate3_peak_rss_under_1gib(repo_root: Path) -> None:
    # A fresh process runs the CLI on the full file; the second run must change no row.
    result = subprocess.run(
        [sys.executable, "-m", "ct_loader.stage_xes"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "stg.bpi_event inserted=0 updated=0" in result.stdout
    peak_kib = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    assert peak_kib < 1024 * 1024
