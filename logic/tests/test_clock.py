"""The replay clock (Phase 4, task 4.3; PHASE_4_PLAN §3 L18, §5.2). Fake connections only."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ct_logic import clock
from ct_logic.types import END_OF_TIME

CUTOVER = datetime(2018, 11, 1, tzinfo=UTC)


class FakeResult:
    def __init__(self, row: tuple[Any, ...] | None, rowcount: int) -> None:
        self._row = row
        self.rowcount = rowcount

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class FakeConn:
    """Records every statement; answers the clock row for SELECTs."""

    def __init__(self, row: tuple[Any, ...] | None, rowcount: int = 1) -> None:
        self.row = row
        self.rowcount = rowcount
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.commits = 0

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.executed.append((sql, tuple(params)))
        if sql.lstrip().upper().startswith("SELECT"):
            return FakeResult(self.row, self.rowcount)
        return FakeResult(None, self.rowcount)

    def commit(self) -> None:
        self.commits += 1


STORED = (
    datetime(2018, 1, 1, tzinfo=UTC),
    "STEPPING",
    604800,
    "logic-20261213T090507Z",
    datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC),
)


def test_parse_as_of_end_is_the_end_of_time() -> None:
    assert clock.parse_as_of("end", CUTOVER) == END_OF_TIME


def test_parse_as_of_cutover_is_the_cutover() -> None:
    assert clock.parse_as_of("cutover", CUTOVER) == CUTOVER


def test_parse_as_of_accepts_utc_with_z() -> None:
    assert clock.parse_as_of("2018-11-01T00:00:00Z", CUTOVER) == datetime(2018, 11, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        "2018-11-01",  # a date is not a time
        "2018-11-01T00:00:00",  # naive
        "2018-11-01T02:00:00+02:00",  # not Z
        "2018-13-01T00:00:00Z",  # no such month
        "tomorrow",
        "",
    ],
)
def test_parse_as_of_refuses_other_text(text: str) -> None:
    with pytest.raises(ValueError):
        clock.parse_as_of(text, CUTOVER)


def test_parse_step_reads_days_and_hours() -> None:
    assert clock.parse_step("7d") == timedelta(days=7)
    assert clock.parse_step("30d") == timedelta(days=30)
    assert clock.parse_step("12h") == timedelta(hours=12)


@pytest.mark.parametrize("text", ["0d", "7w", "", "-1d", "7", "1.5d", "07d"])
def test_parse_step_refuses_other_text(text: str) -> None:
    with pytest.raises(ValueError):
        clock.parse_step(text)


def test_get_reads_the_clock_row() -> None:
    state = clock.get(FakeConn(STORED))
    assert state == clock.ClockState(
        as_of=datetime(2018, 1, 1, tzinfo=UTC),
        mode="STEPPING",
        step_seconds=604800,
        updated_run_id="logic-20261213T090507Z",
        updated_at=datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC),
    )


def test_get_without_a_clock_row_says_how_to_start_one() -> None:
    with pytest.raises(RuntimeError, match=r"ops\.clock"):
        clock.get(FakeConn(None))


def test_advance_adds_the_step_to_as_of() -> None:
    conn = FakeConn(STORED)
    state = clock.advance(conn, timedelta(days=7))
    sql, params = conn.executed[0]
    assert sql.startswith("UPDATE ops.clock SET as_of = as_of + %s")
    assert params == (timedelta(days=7),)
    assert state.as_of == datetime(2018, 1, 1, tzinfo=UTC)  # the fake keeps its row


def test_advance_refuses_a_missing_clock_row() -> None:
    with pytest.raises(RuntimeError, match=r"ops\.clock"):
        clock.advance(FakeConn(None, rowcount=0), timedelta(days=1))


def test_set_upserts_as_of_and_mode_and_returns_the_row() -> None:
    conn = FakeConn(STORED)
    clock.set_(
        conn,
        datetime(2018, 1, 1, tzinfo=UTC),
        mode="FROZEN",
        run_id=None,
    )
    sql, params = conn.executed[0]
    assert sql.startswith("INSERT INTO ops.clock ")
    assert "ON CONFLICT (id) DO UPDATE" in sql
    assert params[0] == datetime(2018, 1, 1, tzinfo=UTC)
    assert params[1] == "FROZEN"
    assert params[3] is None


def test_set_keeps_the_step_unless_one_is_given() -> None:
    conn = FakeConn(STORED)
    clock.set_(conn, datetime(2018, 1, 1, tzinfo=UTC), mode="FROZEN", run_id=None)
    _, params = conn.executed[0]
    assert params[2] is None and params[4] is None

    conn = FakeConn(STORED)
    clock.set_(
        conn, datetime(2018, 1, 1, tzinfo=UTC), mode="STEPPING", run_id=None, step_seconds=86400
    )
    _, params = conn.executed[0]
    assert params[2] == 86400 and params[4] == 86400


@pytest.mark.parametrize(
    ("as_of", "mode"),
    [
        (datetime(2018, 1, 1), "FROZEN"),  # naive
        (datetime(2018, 1, 1, tzinfo=UTC), "PAUSED"),
    ],
)
def test_set_refuses_a_naive_time_and_an_unknown_mode(as_of: datetime, mode: str) -> None:
    with pytest.raises(ValueError):
        clock.set_(FakeConn(STORED), as_of, mode=mode, run_id=None)


def test_set_refuses_a_step_that_is_not_positive() -> None:
    with pytest.raises(ValueError):
        clock.set_(
            FakeConn(STORED),
            datetime(2018, 1, 1, tzinfo=UTC),
            mode="STEPPING",
            run_id=None,
            step_seconds=0,
        )


class _Settings:
    cutover = CUTOVER


def _patch_main(monkeypatch: pytest.MonkeyPatch, conn: FakeConn) -> None:
    class Logic:
        def __enter__(self) -> FakeConn:
            return conn

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(clock, "connect_logic", lambda: Logic())
    monkeypatch.setattr(clock, "load_settings", lambda: _Settings())


def test_main_show_prints_the_clock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_main(monkeypatch, FakeConn(STORED))
    assert clock.main(["show"]) == 0
    out = capsys.readouterr().out
    assert "2018-01-01T00:00:00Z" in out
    assert "STEPPING" in out


def _writes(conn: FakeConn) -> list[tuple[str, tuple[Any, ...]]]:
    return [
        (sql, params)
        for sql, params in conn.executed
        if not sql.lstrip().upper().startswith("SELECT")
    ]


def test_main_freeze_keeps_as_of_and_sets_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn(STORED)
    _patch_main(monkeypatch, conn)
    assert clock.main(["freeze"]) == 0
    sql, params = _writes(conn)[-1]
    assert sql.startswith("INSERT INTO ops.clock")
    assert "FROZEN" in params
    assert STORED[0] in params
    assert conn.commits == 1


def test_main_set_end_uses_the_end_of_time(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn(STORED)
    _patch_main(monkeypatch, conn)
    assert clock.main(["set", "end"]) == 0
    _, params = _writes(conn)[-1]
    assert END_OF_TIME in params
    assert "STEPPING" in params  # the mode is kept


def test_main_advance_takes_a_step(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn(STORED)
    _patch_main(monkeypatch, conn)
    assert clock.main(["advance", "7d"]) == 0
    sql, params = _writes(conn)[-1]
    assert sql.startswith("UPDATE ops.clock SET as_of = as_of + %s")
    assert params == (timedelta(days=7),)


def test_main_rejects_an_unknown_command(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_main(monkeypatch, FakeConn(STORED))
    with pytest.raises(SystemExit):
        clock.main(["rewind"])


def test_main_step_sets_stepping_and_the_step_size(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConn(STORED)
    _patch_main(monkeypatch, conn)
    assert clock.main(["step", "12h"]) == 0
    sql, params = _writes(conn)[-1]
    assert sql.startswith("INSERT INTO ops.clock")
    assert "STEPPING" in params
    assert 43200 in params
