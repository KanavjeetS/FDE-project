"""The replay CLI (PHASE_4_PLAN sections 5.2 and 7.1, task 4.18): one run per tick, clock set.

Ticks run from --from in steps of --step up to --to; the last tick is --to itself. With --to end the
steps stop at the data end (feat.build.data_end) and a final tick at `end` (9999-12-31T23:59:59Z)
closes the replay.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ct_logic import features, replay
from ct_logic import run as run_module
from ct_logic.run import RunResult
from ct_logic.types import END_OF_TIME


def _d(day: int, month: int = 2) -> datetime:
    return datetime(2018, month, day, tzinfo=UTC)


class _Conn:
    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def commit(self) -> None:
        return None


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run(self, conn: object, **kwargs: Any) -> RunResult:
        self.calls.append(kwargs)
        return RunResult(
            run_id=f"logic-20261214T0900{len(self.calls):02d}Z",
            as_of=kwargs["as_of"],
            engine="zen",
            counts={},
            export_sha256=None,
            export_path=kwargs["export_path"],
        )


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr(replay, "connect_logic", lambda: _Conn())
    monkeypatch.setattr(replay, "run", rec.run)
    monkeypatch.setattr(features, "ensure_item_facts", lambda conn, activities: (False, _d(6, 4)))
    return rec


def test_schedule_steps_from_start_and_ends_on_stop() -> None:
    assert replay.schedule(_d(15), _d(6, 4), timedelta(days=30)) == [
        _d(15),
        _d(17, 3),
        _d(6, 4),
    ]


def test_schedule_has_no_duplicate_when_stop_is_a_step() -> None:
    start = datetime(2018, 1, 1, tzinfo=UTC)
    stop = datetime(2018, 1, 3, tzinfo=UTC)
    assert replay.schedule(start, stop, timedelta(days=1)) == [
        start,
        datetime(2018, 1, 2, tzinfo=UTC),
        stop,
    ]


def test_schedule_with_equal_start_and_stop_is_one_tick() -> None:
    assert replay.schedule(_d(15), _d(15), timedelta(days=7)) == [_d(15)]


def test_schedule_refuses_a_stop_before_the_start() -> None:
    with pytest.raises(ValueError, match="before"):
        replay.schedule(_d(15), _d(14), timedelta(days=1))


def test_main_runs_each_tick_with_the_clock_set(recorder: _Recorder) -> None:
    code = replay.main(
        ["--from", "2018-02-15T00:00:00Z", "--to", "2018-04-06T00:00:00Z", "--step", "30d"]
    )
    assert code == 0
    assert [call["as_of"] for call in recorder.calls] == [_d(15), _d(17, 3), _d(6, 4)]
    assert all(call["set_clock"] is True for call in recorder.calls)
    assert all(call["export_path"] is None for call in recorder.calls)


def test_main_to_end_steps_to_the_data_end_then_runs_at_end(recorder: _Recorder) -> None:
    code = replay.main(["--from", "2018-02-15T00:00:00Z", "--to", "end", "--step", "30d"])
    assert code == 0
    assert [call["as_of"] for call in recorder.calls] == [
        _d(15),
        _d(17, 3),
        _d(6, 4),
        END_OF_TIME,
    ]


def test_main_writes_an_export_per_tick_when_asked(
    recorder: _Recorder, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_module, "WORK_DIR", tmp_path)
    assert (
        replay.main(
            [
                "--from",
                "2018-02-15T00:00:00Z",
                "--to",
                "2018-02-16T00:00:00Z",
                "--step",
                "1d",
                "--export",
                "auto",
            ]
        )
        == 0
    )
    paths = [call["export_path"] for call in recorder.calls]
    assert paths == [
        tmp_path / "exceptions-20180215T000000Z.jsonl",
        tmp_path / "exceptions-20180216T000000Z.jsonl",
    ]


def test_main_passes_the_engine_name_through(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_engine(name: str) -> object:
        seen.append(name)
        return object()

    monkeypatch.setattr(replay, "make_engine", fake_engine)
    assert (
        replay.main(
            [
                "--from",
                "2018-02-15T00:00:00Z",
                "--to",
                "2018-02-15T00:00:00Z",
                "--step",
                "1d",
                "--engine",
                "reference",
            ]
        )
        == 0
    )
    assert seen == ["reference"]


@pytest.mark.parametrize(
    "argv",
    [
        ["--from", "2018-02-15", "--to", "end", "--step", "30d"],
        ["--from", "2018-02-15T00:00:00Z", "--to", "end", "--step", "7w"],
        ["--from", "2018-02-15T00:00:00Z", "--to", "2018-02-01T00:00:00Z", "--step", "1d"],
    ],
)
def test_main_refuses_bad_arguments_with_exit_2(recorder: _Recorder, argv: list[str]) -> None:
    assert replay.main(argv) == 2
    assert recorder.calls == []


def test_main_reports_a_failing_tick_with_exit_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(conn: object, **kwargs: Any) -> RunResult:
        raise RuntimeError("database went away")

    monkeypatch.setattr(replay, "connect_logic", lambda: _Conn())
    monkeypatch.setattr(replay, "run", boom)
    code = replay.main(
        ["--from", "2018-02-15T00:00:00Z", "--to", "2018-02-15T00:00:00Z", "--step", "1d"]
    )
    assert code == 1
