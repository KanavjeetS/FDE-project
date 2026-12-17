"""The logic run log, ops.logic_run (Phase 4, task 4.3). Fake connections only."""

from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from ct_logic import runlog


class FakeResult:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class FakeConn:
    def __init__(self, rowcount: int = 1) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = rowcount

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.executed.append((sql, tuple(params)))
        return FakeResult(self.rowcount)


START = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
FINISH = datetime(2026, 12, 13, 9, 6, 0, tzinfo=UTC)


def _start(conn: FakeConn, engine: str = "zen") -> None:
    runlog.start(
        conn,
        run_id="logic-20261213T090507Z",
        as_of=datetime(2018, 1, 1, tzinfo=UTC),
        engine=engine,
        rules={"R1": "R1-1+ab12cd34", "DQ1": "DQ1-1+00ff00ff"},
        settings={"tolerance_cents": 100, "resolve_entities": True},
        fingerprint="ab" * 32,
        started_at=START,
    )


def test_start_inserts_a_running_row() -> None:
    conn = FakeConn()
    _start(conn)
    sql, params = conn.executed[0]
    assert sql.startswith("INSERT INTO ops.logic_run ")
    assert "'running'" in sql
    run_id, as_of, engine, rules, settings, fingerprint, started_at = params
    assert run_id == "logic-20261213T090507Z"
    assert as_of == datetime(2018, 1, 1, tzinfo=UTC)
    assert engine == "zen"
    assert isinstance(rules, Jsonb)
    assert rules.obj == {"R1": "R1-1+ab12cd34", "DQ1": "DQ1-1+00ff00ff"}
    assert isinstance(settings, Jsonb)
    assert settings.obj == {"tolerance_cents": 100, "resolve_entities": True}
    assert fingerprint == "ab" * 32
    assert started_at == START


def test_start_accepts_the_reference_engine() -> None:
    conn = FakeConn()
    _start(conn, engine="reference")
    assert conn.executed[0][1][2] == "reference"


def test_start_refuses_an_unknown_engine() -> None:
    with pytest.raises(ValueError, match="engine"):
        _start(FakeConn(), engine="excel")


def test_finish_writes_status_counts_hash_and_time() -> None:
    conn = FakeConn()
    runlog.finish(
        conn,
        run_id="logic-20261213T090507Z",
        status="ok",
        counts={"exceptions": 34, "features": 1200},
        export_sha256="cd" * 32,
        finished_at=FINISH,
    )
    sql, params = conn.executed[0]
    assert sql.startswith("UPDATE ops.logic_run SET finished_at = %s")
    assert "AND status = 'running'" in sql
    finished_at, status, counts, export_sha256, run_id = params
    assert finished_at == FINISH
    assert status == "ok"
    assert isinstance(counts, Jsonb)
    assert counts.obj == {"exceptions": 34, "features": 1200}
    assert export_sha256 == "cd" * 32
    assert run_id == "logic-20261213T090507Z"


def test_finish_allows_no_export() -> None:
    conn = FakeConn()
    runlog.finish(
        conn,
        run_id="logic-20261213T090507Z",
        status="failed",
        counts={},
        export_sha256=None,
        finished_at=FINISH,
    )
    assert conn.executed[0][1][3] is None


def test_finish_rejects_an_unknown_status() -> None:
    with pytest.raises(ValueError, match="'ok' or 'failed'"):
        runlog.finish(
            FakeConn(),
            run_id="logic-20261213T090507Z",
            status="done",
            counts={},
            export_sha256=None,
            finished_at=FINISH,
        )


def test_finish_refuses_a_run_that_is_not_running() -> None:
    with pytest.raises(RuntimeError, match=r"ops\.logic_run"):
        runlog.finish(
            FakeConn(rowcount=0),
            run_id="logic-20261213T090507Z",
            status="ok",
            counts={},
            export_sha256=None,
            finished_at=FINISH,
        )
