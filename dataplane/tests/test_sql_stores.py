"""Tests for the SQL-backed cursor store and dead-letter sink (Phase 1, task 1.3).

The stores take any object with `execute(sql, params)`, so these tests use a fake and check
the statements and parameters. Live behaviour against Postgres is in tests/smoke.
"""

from __future__ import annotations

from collections.abc import Sequence

from ct_dataplane.cursor import SqlCursorStore
from ct_dataplane.dead_letter import DeadLetter, SqlDeadLetters


class FakeExecutor:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.rows = rows or []
        self.calls: list[tuple[str, Sequence[object]]] = []

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        self.calls.append((sql, tuple(params)))
        return self.rows


def test_get_returns_the_saved_cursor_value() -> None:
    executor = FakeExecutor(rows=[("42",)])
    cursor = SqlCursorStore(executor).get("tabular", "incremental")

    assert cursor == "42"
    sql, params = executor.calls[0]
    assert "FROM ops.cursor" in sql
    assert params == ("tabular", "incremental")


def test_get_returns_none_when_no_cursor_is_saved() -> None:
    assert SqlCursorStore(FakeExecutor(rows=[])).get("tabular", "incremental") is None


def test_set_upserts_on_connector_and_stream() -> None:
    executor = FakeExecutor()
    SqlCursorStore(executor).set("tabular", "incremental", "7", "load-9")

    sql, params = executor.calls[0]
    assert "INSERT INTO ops.cursor" in sql
    assert "ON CONFLICT (connector, stream) DO UPDATE" in sql
    assert params == ("tabular", "incremental", "7", "load-9")


def test_a_dead_letter_is_inserted_with_its_attempts_and_error() -> None:
    executor = FakeExecutor()
    letter = DeadLetter(
        connector="tabular",
        source_uri="file:///in/x.csv",
        load_id="load-9",
        attempts=3,
        error="db busy",
        cursor_position="42|x.csv",
    )
    SqlDeadLetters(executor).record(letter)

    sql, params = executor.calls[0]
    assert "INSERT INTO ops.dead_letter" in sql
    assert "cursor_position" in sql
    assert params == ("tabular", "file:///in/x.csv", "load-9", 3, "db busy", "42|x.csv")
