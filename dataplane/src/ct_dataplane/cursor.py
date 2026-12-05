"""Cursor store: where each connector stream resumes (Phase 1, task 1.3).

A cursor is saved after every record the runner has written or dead-lettered, so a crash
resumes at the last record that was handled. `SqlCursorStore` writes to `ops.cursor`
through any object with `execute(sql, params)`; the stack's Postgres adapter is one.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class SqlExecutor(Protocol):
    """Runs one parameterised statement and returns its rows (empty for writes)."""

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]: ...


class CursorStore(Protocol):
    def get(self, connector: str, stream: str) -> str | None: ...

    def set(self, connector: str, stream: str, value: str, load_id: str) -> None: ...


class InMemoryCursorStore:
    """Cursors kept in memory; used by unit tests and dry runs."""

    def __init__(self) -> None:
        self._values: dict[tuple[str, str], tuple[str, str]] = {}

    def get(self, connector: str, stream: str) -> str | None:
        entry = self._values.get((connector, stream))
        return None if entry is None else entry[0]

    def set(self, connector: str, stream: str, value: str, load_id: str) -> None:
        self._values[(connector, stream)] = (value, load_id)


class SqlCursorStore:
    """Cursors in `ops.cursor`, one row per connector and stream."""

    def __init__(self, db: SqlExecutor) -> None:
        self._db = db

    def get(self, connector: str, stream: str) -> str | None:
        rows = self._db.execute(
            "SELECT cursor_value FROM ops.cursor WHERE connector = %s AND stream = %s",
            (connector, stream),
        )
        if not rows:
            return None
        return str(rows[0][0])

    def set(self, connector: str, stream: str, value: str, load_id: str) -> None:
        self._db.execute(
            "INSERT INTO ops.cursor (connector, stream, cursor_value, load_id) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (connector, stream) DO UPDATE SET "
            "cursor_value = EXCLUDED.cursor_value, load_id = EXCLUDED.load_id, updated_at = now()",
            (connector, stream, value, load_id),
        )
