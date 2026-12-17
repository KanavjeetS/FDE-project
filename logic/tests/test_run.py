"""The orchestrator's helpers, lock and CLI exit codes (PHASE_4_PLAN sections 6.1, 7.1; task 4.18).

The database paths are in tests/smoke/logic/test_run_live.py (they need the scratch fixture). Here
the connection is a small fake that only answers the advisory-lock statement, or main() is run with
run() replaced.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_logic import run as run_module
from ct_logic.clock import ClockState
from ct_logic.paths import LOGIC_ROOT
from ct_logic.reference import ReferenceEngine
from ct_logic.run import (
    LockHeld,
    RunResult,
    UsageError,
    export_destination,
    main,
    resolve_scope,
    run,
)
from ct_logic.types import END_OF_TIME, RULE_IDS

AS_OF = datetime(2018, 2, 15, tzinfo=UTC)


class _Row:
    def __init__(self, values: tuple[object, ...]) -> None:
        self._values = values

    def fetchone(self) -> tuple[object, ...]:
        return self._values


class _FakeConn:
    """Answers the advisory-lock statement; any other statement fails the test."""

    def __init__(self, lock_granted: bool) -> None:
        self.lock_granted = lock_granted
        self.statements: list[str] = []
        self.commits = 0

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: object = None) -> _Row:
        self.statements.append(sql)
        if "pg_try_advisory_lock" in sql:
            return _Row((self.lock_granted,))
        raise AssertionError(f"unexpected statement: {sql}")

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        return None


def test_resolve_scope_keeps_rule_id_order_and_drops_repeats() -> None:
    assert resolve_scope(["R3", "R1", "R3"]) == ("R1", "R3")
    assert resolve_scope(RULE_IDS) == RULE_IDS


@pytest.mark.parametrize("names", [[], ["R9"], ["r1"], ["R1", "DQ2"]])
def test_resolve_scope_refuses_unknown_or_empty_lists(names: list[str]) -> None:
    with pytest.raises(UsageError):
        resolve_scope(names)


def test_export_destination_choices(tmp_path: Path) -> None:
    assert export_destination(None, AS_OF) is None
    assert export_destination("auto", AS_OF) == (
        run_module.WORK_DIR / "exceptions-20180215T000000Z.jsonl"
    )
    assert export_destination("auto", END_OF_TIME) == run_module.WORK_DIR / "exceptions-end.jsonl"
    assert export_destination(str(tmp_path / "x.jsonl"), AS_OF) == tmp_path / "x.jsonl"


def test_work_dir_is_the_git_ignored_logic_output_folder() -> None:
    assert LOGIC_ROOT.parent / "data" / "work" / "logic" == run_module.WORK_DIR


def test_run_refuses_a_second_concurrent_run_without_touching_anything() -> None:
    conn = _FakeConn(lock_granted=False)
    with pytest.raises(LockHeld):
        run(
            conn,  # type: ignore[arg-type]
            as_of=AS_OF,
            engine=ReferenceEngine(),
            now=lambda: AS_OF,
        )
    assert len(conn.statements) == 1  # the lock attempt only: no unlock of someone else's lock
    assert "pg_try_advisory_lock(hashtext('ct_logic'))" in conn.statements[0]


def test_run_refuses_an_unknown_rule_before_taking_the_lock() -> None:
    conn = _FakeConn(lock_granted=True)
    with pytest.raises(UsageError):
        run(
            conn,  # type: ignore[arg-type]
            as_of=AS_OF,
            engine=ReferenceEngine(),
            rules=["R9"],
            now=lambda: AS_OF,
        )
    assert conn.statements == []


def _result(as_of: datetime, export_path: Path | None) -> RunResult:
    return RunResult(
        run_id="logic-20180215T000000Z",
        as_of=as_of,
        engine="zen",
        counts={"R1": {"fired": 0}},
        export_sha256="c" * 64,
        export_path=export_path,
    )


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"calls": []}

    def fake_run(conn: object, **kwargs: Any) -> RunResult:
        seen["calls"].append(kwargs)
        return _result(kwargs["as_of"], kwargs["export_path"])

    monkeypatch.setattr(run_module, "run", fake_run)
    monkeypatch.setattr(run_module, "connect_logic", lambda: _FakeConn(lock_granted=True))
    monkeypatch.setattr(run_module, "_clock_state", lambda conn: None)
    return seen


def test_main_runs_an_explicit_time_and_prints_the_summary(
    captured: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--as-of", "2018-02-15T00:00:00Z", "--no-risk", "--no-declare", "--export", "auto"]
    )
    assert code == 0
    call = captured["calls"][0]
    assert call["as_of"] == AS_OF
    assert call["risk"] is False and call["declare"] is False
    assert call["set_clock"] is True  # no clock row yet: the run creates it
    assert call["export_path"] == run_module.WORK_DIR / "exceptions-20180215T000000Z.jsonl"
    out = capsys.readouterr().out
    assert "run_id=logic-20180215T000000Z" in out
    assert "export_sha256=" + "c" * 64 in out


def test_main_as_of_clock_reads_the_clock_and_sets_it_back(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = ClockState(
        as_of=AS_OF,
        mode="STEPPING",
        step_seconds=604800,
        updated_run_id=None,
        updated_at=AS_OF,
    )
    monkeypatch.setattr(run_module, "_clock_state", lambda conn: state)
    assert main(["--as-of", "clock"]) == 0
    call = captured["calls"][0]
    assert call["as_of"] == AS_OF
    assert call["set_clock"] is True
    assert call["resolve_entities"] is None


def test_main_with_an_existing_clock_and_explicit_time_leaves_the_clock(
    captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = ClockState(AS_OF, "FROZEN", 604800, None, AS_OF)
    monkeypatch.setattr(run_module, "_clock_state", lambda conn: state)
    assert main(["--as-of", "end", "--resolve-entities", "false", "--rules", "R1,R3"]) == 0
    call = captured["calls"][0]
    assert call["as_of"] == END_OF_TIME
    assert call["set_clock"] is False
    assert call["resolve_entities"] is False
    assert call["rules"] == ("R1", "R3")


def test_main_as_of_clock_without_a_clock_row_is_a_usage_error(
    captured: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--as-of", "clock"]) == 2
    assert captured["calls"] == []
    assert "ops.clock" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--as-of", "2018-02-15"],
        ["--as-of", "2018-02-15T00:00:00Z", "--rules", "R9"],
        ["--as-of", "2018-02-15T00:00:00Z", "--rules", ""],
    ],
)
def test_main_refuses_bad_usage_with_exit_2(
    captured: dict[str, Any], argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_database() -> None:
        raise AssertionError("usage errors must not reach the database")

    monkeypatch.setattr(run_module, "connect_logic", no_database)
    assert main(argv) == 2
    assert captured["calls"] == []


def test_main_exit_4_when_another_run_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def held(conn: object, **kwargs: Any) -> RunResult:
        raise LockHeld("another logic run holds the lock")

    monkeypatch.setattr(run_module, "run", held)
    monkeypatch.setattr(run_module, "connect_logic", lambda: _FakeConn(lock_granted=True))
    monkeypatch.setattr(run_module, "_clock_state", lambda conn: None)
    assert main(["--as-of", "2018-02-15T00:00:00Z"]) == 4
    assert "another logic run" in capsys.readouterr().err


def test_main_exit_1_on_a_failed_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(conn: object, **kwargs: Any) -> RunResult:
        raise RuntimeError("no OK event in ont.process_event")

    monkeypatch.setattr(run_module, "run", failing)
    monkeypatch.setattr(run_module, "connect_logic", lambda: _FakeConn(lock_granted=True))
    monkeypatch.setattr(run_module, "_clock_state", lambda conn: None)
    assert main(["--as-of", "2018-02-15T00:00:00Z"]) == 1
    assert "no OK event" in capsys.readouterr().err
