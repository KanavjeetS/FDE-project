"""Fixtures for the Gate 3 acceptance suite (Phase 3, task 3.22).

Every database fixture opens a read-only session (default_transaction_read_only=on), so no Gate 3
test can write to Postgres. Nothing here prints a connection string or a secret; run the suite with
`--tb=short` (make gate3 does).
"""

from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest

from ct_dataplane.db import connect_app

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
        pytest.fail("Postgres is not reachable or refused the login: run make up-core, make env")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def app(settings: dict[str, str]) -> Iterator[Conn]:
    """The application login ct_app without any SET ROLE (read only)."""
    if not settings.get("PG_APP_PASSWORD", ""):
        pytest.skip("PG_APP_PASSWORD is empty: run make env and make db-migrate")
    conn = connect_app(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()
