"""psycopg adapter for the SqlExecutor protocol (Phase 1, task 1.8).

The connection runs in autocommit mode. Each statement is then its own transaction, and the sink's
single statement is atomic (see sinks.py). Errors propagate to the runner, which retries and then
dead-letters the record.
"""

from __future__ import annotations

from collections.abc import Sequence

import psycopg


class PgExecutor:
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]]) -> None:
        connection.autocommit = True
        self._connection = connection

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            if cursor.description is None:
                return []
            return [tuple(row) for row in cursor.fetchall()]
