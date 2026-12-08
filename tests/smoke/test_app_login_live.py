"""Live check of the application login, ct_app (migration 0005; ADR-14 item A, ADR-15).

The application logs in as ct_app, not as the database owner. These tests log in the same way and
check that no superuser or writer right can be reached from it, and that the one write path still
works. Every test runs in one transaction that is rolled back. Needs `make env` (which fills
PG_APP_PASSWORD) and `make db-migrate` (which sets the role's password from it).
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator

import psycopg
import psycopg.errors
import pytest

Conn = psycopg.Connection[tuple[object, ...]]


@pytest.fixture
def app(settings: dict[str, str]) -> Iterator[Conn]:
    password = settings.get("PG_APP_PASSWORD", "")
    if not password:
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=settings.get("PG_APP_USER", "ct_app"),
        password=password,
        connect_timeout=10,
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def _denied(conn: Conn, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql)


def test_the_app_login_is_not_a_superuser_and_cannot_bypass_row_security(app: Conn) -> None:
    assert _one(app, "SELECT current_user") == "ct_app"
    assert _one(app, "SELECT rolsuper FROM pg_roles WHERE rolname = current_user") is False
    assert _one(app, "SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user") is False
    assert _one(app, "SELECT rolcreaterole FROM pg_roles WHERE rolname = current_user") is False


def test_reset_role_gives_back_only_the_ingest_rights(app: Conn) -> None:
    app.execute("SET ROLE ct_ingest")
    app.execute("RESET ROLE")
    assert _one(app, "SELECT current_user") == "ct_app"
    _denied(app, "UPDATE raw.manifest SET load_id = load_id WHERE false")
    _denied(app, "SELECT count(*) FROM raw.acl_audit")
    _denied(
        app,
        "INSERT INTO raw.location_acl (source_system, source_uri, principal, granted_load_id) "
        "VALUES ('tabular', 'x', 'group:x', 'probe')",
    )


@pytest.mark.parametrize("role", ["ct", "ct_writer", "ct_reader"])
def test_the_app_login_cannot_switch_to_another_role(app: Conn, role: str) -> None:
    _denied(app, f"SET ROLE {role}")


def test_the_write_function_runs_as_a_role_that_is_not_a_superuser(app: Conn) -> None:
    owner = _one(
        app,
        "SELECT r.rolname FROM pg_proc AS p JOIN pg_roles AS r ON r.oid = p.proowner "
        "WHERE p.proname = 'accept_version'",
    )
    assert owner == "ct_writer"
    assert _one(app, "SELECT rolsuper FROM pg_roles WHERE rolname = 'ct_writer'") is False
    assert _one(app, "SELECT rolbypassrls FROM pg_roles WHERE rolname = 'ct_writer'") is False
    assert _one(app, "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'ct_writer'") is False


def test_the_app_login_still_writes_through_accept_version(app: Conn) -> None:
    app.execute("SET ROLE ct_ingest")
    digest = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    written = _one(
        app,
        "SELECT raw.accept_version('tabular', %s, %s, 'text/csv', NULL, NULL, now(), "
        "'probe', '{}'::jsonb, NULL, %s::text[])",
        (f"probe-{uuid.uuid4().hex}.csv", digest, ["group:east"]),
    )
    assert written is True
