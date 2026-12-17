"""The lead-time command (Phase 4, task 4.15; PHASE_4_PLAN sections 7.1 and L27). No database.

The population comes from a monkeypatched feature stream; the connection is a recorder. The
training itself is the one of test_leadtime_model.py (synthetic items, same seed).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from test_leadtime_model import DATA_END, synthetic_items

from ct_logic import config, db, features
from ct_logic.leadtime import cli, dataset
from ct_logic.leadtime.dataset import Item

AS_OF = datetime(2018, 10, 15, tzinfo=UTC)
CFG, ROLES = config.load()


def _row(item: Item) -> dict[str, Any]:
    return {
        "item_id": item.item_id,
        "supplier_id": item.supplier_id,
        "flow_type": item.flow_type,
        "spend_area": item.spend_area,
        "doc_type": item.doc_type,
        "net_value_eur": item.net_value_eur,
        "promised_date": item.promised_date,
        "c_at": item.c_at,
        "gr_first_at": item.gr_first_at,
        "gr_ev_tsq": item.gr_ev_tsq,
    }


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _Conn:
    def __init__(self, lock: bool = True) -> None:
        self.lock = lock
        self.calls: list[tuple[str, object]] = []
        self.commits = 0
        self.closed = False

    def execute(self, sql: str, params: object = None) -> _Cursor:
        self.calls.append((sql, params))
        if "pg_try_advisory_lock" in sql:
            return _Cursor((self.lock,))
        if "FROM ops.logic_run" in sql:
            return _Cursor(None)
        return _Cursor(None)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_run_trains_writes_the_outputs_and_predicts_only_when_shipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = synthetic_items(1500)

    def stream(conn: object, sql_file: str, params: object) -> Iterator[dict[str, Any]]:
        assert sql_file == "leadtime_dataset.sql"
        yield from (_row(item) for item in items)

    monkeypatch.setattr(features, "stream", stream)
    conn = _Conn()
    report, written = cli.run(
        conn,  # type: ignore[arg-type]
        leadtime=CFG.leadtime,
        activities=ROLES,
        data_end=DATA_END,
        as_of=AS_OF,
        run_id="logic-20261214T090000Z",
        out_root=tmp_path,
    )
    assert report.shipped is True
    assert (tmp_path / "leadtime-1" / "p50.txt").is_file()
    assert (tmp_path / "leadtime-report.json").is_file()
    assert written > 0
    assert conn.commits == 1
    inserts = [sql for sql, _ in conn.calls if sql.startswith("INSERT INTO feat.lead_time_pred")]
    assert len(inserts) == written


def test_the_population_is_loaded_with_the_activity_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def stream(conn: object, sql_file: str, params: dict[str, object]) -> Iterator[dict[str, Any]]:
        seen.update(params)
        yield from ()

    monkeypatch.setattr(features, "stream", stream)
    assert cli.load_items(_Conn(), ROLES) == []  # type: ignore[arg-type]
    assert seen == dataset.params(ROLES)


def test_the_usage_error_exits_with_two() -> None:
    with pytest.raises(SystemExit) as refused:
        cli.main(["--no-such-option"])
    assert refused.value.code == 2


def test_a_failed_connection_exits_with_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable() -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(db, "connect_logic", unreachable)
    assert cli.main([]) == 1
    assert "RuntimeError: no database" in capsys.readouterr().out


def test_a_held_lock_exits_with_four_and_closes_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Conn(lock=False)
    monkeypatch.setattr(db, "connect_logic", lambda: conn)
    assert cli.main([]) == cli.EXIT_LOCKED
    assert conn.closed is True
    assert not any("pg_advisory_unlock" in sql for sql, _ in conn.calls)


def test_a_failing_run_exits_with_one_and_releases_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _Conn(lock=True)
    monkeypatch.setattr(db, "connect_logic", lambda: conn)
    monkeypatch.setattr(features, "ensure_item_facts", lambda *a, **k: (False, DATA_END))

    def broken_clock(_: object) -> None:
        raise RuntimeError("clock row missing")

    monkeypatch.setattr(cli.clock, "get", broken_clock)
    assert cli.main([]) == cli.EXIT_FAILURE
    assert any("pg_advisory_unlock" in sql for sql, _ in conn.calls)
    assert conn.closed is True
