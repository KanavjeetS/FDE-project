"""The shared loader core: the loader login, load ids and the run log (Phase 3, task 3.2).

Fake connections only: the live login and the grants are tested in tests/smoke/test_stg_bpi_live.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from ct_loader import db, runlog
from ct_loader.runlog import TableCounts


class FakeResult:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class FakeConn:
    def __init__(self, rowcount: int = 1) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0
        self.rowcount = rowcount

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.executed.append((sql, tuple(params)))
        return FakeResult(self.rowcount)

    def commit(self) -> None:
        self.commits += 1


def test_connect_loader_switches_role_and_zone_then_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeConn()
    seen: dict[str, dict[str, str]] = {}

    def fake_connect_app(values: dict[str, str]) -> FakeConn:
        seen["values"] = values
        return fake

    monkeypatch.setattr(db, "connect_app", fake_connect_app)
    conn = db.connect_loader({"PG_HOST": "db.local"})
    assert conn is fake
    assert seen["values"] == {"PG_HOST": "db.local"}
    assert [sql for sql, _ in fake.executed] == ["SET ROLE ct_loader", "SET TIME ZONE 'UTC'"]
    assert fake.commits == 1


def test_connect_loader_closes_the_connection_when_the_role_switch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Refused(FakeConn):
        def __init__(self) -> None:
            super().__init__()
            self.closed = False

        def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
            raise RuntimeError("permission denied to set role")

        def close(self) -> None:
            self.closed = True

    refused = Refused()
    monkeypatch.setattr(db, "connect_app", lambda values: refused)
    with pytest.raises(RuntimeError, match="set role"):
        db.connect_loader({"PG_HOST": "db.local"})
    assert refused.closed is True


def test_connect_loader_without_values_reads_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeConn()
    seen: dict[str, dict[str, str]] = {}

    def fake_connect_app(values: dict[str, str]) -> FakeConn:
        seen["values"] = values
        return fake

    monkeypatch.setattr(db, "settings", lambda: {"PG_HOST": "from-settings"})
    monkeypatch.setattr(db, "connect_app", fake_connect_app)
    assert db.connect_loader() is fake
    assert seen["values"] == {"PG_HOST": "from-settings"}


def test_new_load_id_is_step_and_utc_stamp() -> None:
    assert db.new_load_id("land", datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)) == (
        "land-20261213T090507Z"
    )


def test_new_load_id_converts_an_aware_time_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    assert db.new_load_id("stage_xes", datetime(2026, 12, 13, 11, 5, 7, tzinfo=plus_two)) == (
        "stage_xes-20261213T090507Z"
    )


def test_new_load_id_takes_a_naive_time_as_utc() -> None:
    assert db.new_load_id("dq_bpi", datetime(2026, 12, 13, 9, 5, 7)) == "dq_bpi-20261213T090507Z"


def test_table_counts_stale_defaults_to_zero() -> None:
    assert TableCounts(inserted=1, updated=2, unchanged=3) == TableCounts(1, 2, 3, 0)


def test_start_inserts_a_running_row() -> None:
    conn = FakeConn()
    runlog.start(
        conn,
        step="stage_xes",
        load_id="stage_xes-20261213T090507Z",
        started_at=datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC),
        source_system="bpi",
        file_sha256="ab" * 32,
    )
    sql, params = conn.executed[0]
    assert sql.startswith("INSERT INTO ops.load_run ")
    assert "'running'" in sql
    assert params == (
        "stage_xes-20261213T090507Z",
        "stage_xes",
        "bpi",
        "ab" * 32,
        datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC),
    )


def test_finish_writes_status_counts_and_time() -> None:
    conn = FakeConn()
    runlog.finish(
        conn,
        load_id="land-20261213T090507Z",
        status="ok",
        counts={"raw.manifest": TableCounts(inserted=1, updated=0, unchanged=5)},
        finished_at=datetime(2026, 12, 13, 9, 6, 0, tzinfo=UTC),
    )
    sql, params = conn.executed[0]
    assert sql.startswith("UPDATE ops.load_run SET finished_at")
    finished_at, status, counts, load_id = params
    assert finished_at == datetime(2026, 12, 13, 9, 6, 0, tzinfo=UTC)
    assert status == "ok"
    assert isinstance(counts, Jsonb)
    assert counts.obj == {"raw.manifest": {"inserted": 1, "updated": 0, "unchanged": 5, "stale": 0}}
    assert load_id == "land-20261213T090507Z"


def test_finish_rejects_an_unknown_status() -> None:
    with pytest.raises(ValueError, match="'ok' or 'failed'"):
        runlog.finish(
            FakeConn(),
            load_id="x",
            status="done",
            counts={},
            finished_at=datetime(2026, 12, 13, tzinfo=UTC),
        )


def test_finish_refuses_a_load_id_that_was_never_started() -> None:
    with pytest.raises(RuntimeError, match=r"ops\.load_run"):
        runlog.finish(
            FakeConn(rowcount=0),
            load_id="missing",
            status="failed",
            counts={},
            finished_at=datetime(2026, 12, 13, tzinfo=UTC),
        )


def test_is_noop_ignores_stale_and_unchanged() -> None:
    assert runlog.is_noop({"a": TableCounts(0, 0, 9, 4), "b": TableCounts(0, 0, 0)})
    assert runlog.is_noop({}) is True
    assert not runlog.is_noop({"a": TableCounts(1, 0, 0)})
    assert not runlog.is_noop({"a": TableCounts(0, 1, 0)})


def test_format_counts_one_sorted_line_per_table() -> None:
    counts = {
        "stg.bpi_event": TableCounts(inserted=2, updated=1, unchanged=7, stale=0),
        "stg.bpi_case": TableCounts(inserted=0, updated=0, unchanged=3, stale=1),
    }
    assert runlog.format_counts(counts) == (
        "stg.bpi_case inserted=0 updated=0 unchanged=3 stale=1\n"
        "stg.bpi_event inserted=2 updated=1 unchanged=7 stale=0"
    )
    assert runlog.format_counts({}) == ""
