"""Fixtures for the Gate 4 acceptance suite (Phase 4, task 4.21).

The database fixture opens a read-only session (default_transaction_read_only=on, UTC), so no Gate 4
test can write to Postgres. Settings come from the root tests/conftest.py (.env, then the process
environment). Nothing here prints a connection string or a secret. An unreachable database skips
the test with a reason; it does not fail the suite.
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

Conn = psycopg.Connection[tuple[object, ...]]
READ_ONLY = "-c default_transaction_read_only=on -c TimeZone=UTC"


@pytest.fixture
def owner(settings: dict[str, str]) -> Iterator[Conn]:
    """The database owner login in a read-only, UTC session. Rolled back at the end."""
    try:
        conn: Conn = psycopg.connect(
            host=settings.get("PG_HOST", "localhost"),
            port=int(settings.get("PG_PORT", "5432")),
            dbname=settings.get("PG_DB", "controltower"),
            user=settings.get("PG_USER", "ct"),
            password=settings.get("PG_PASSWORD", ""),
            connect_timeout=10,
            options=READ_ONLY,
        )
    except psycopg.OperationalError:
        pytest.skip("Postgres is not reachable or refused the login: run make up-core and make env")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()
