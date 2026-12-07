"""Shared live-database fixtures for the data-plane tests (Phase 1, tasks 1.2b and 1.8).

Each live test gets one connection with autocommit off. The test runs inside its transaction, and
the fixture rolls it back at the end, so the dev database keeps no probe rows. Needs `make up-core`.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import psycopg
import pytest


class InTransaction:
    """The SqlExecutor shape the sink needs, on a connection that is never committed."""

    def __init__(self, conn: psycopg.Connection[tuple[object, ...]]) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        with self._conn.cursor() as cursor:
            cursor.execute(sql, params)
            if cursor.description is None:
                return []
            return [tuple(row) for row in cursor.fetchall()]


@pytest.fixture
def transaction(settings: dict[str, str]) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    conn: psycopg.Connection[tuple[object, ...]] = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def executor(transaction: psycopg.Connection[tuple[object, ...]]) -> InTransaction:
    return InTransaction(transaction)
