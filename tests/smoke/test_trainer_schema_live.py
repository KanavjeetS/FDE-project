"""Live check of schema trainer and the ct_trainer role (Phase 3, task 3.14; DESIGN §10; D7).

Migration 0009 is applied by `make db-migrate`. The owner connection checks the catalog and applies
the file twice. The application login ct_app reaches the other roles only through SET ROLE, and it
must reach nothing in schema trainer. Every test runs inside a transaction that is rolled back, so
the database keeps no probe rows. Needs `make env` and `make db-migrate`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import psycopg.errors
import pytest

from ct_dataplane.db import connect_app

Conn = psycopg.Connection[tuple[object, ...]]

# Roles that ct_app may set (migrations 0005-0007). None of them may touch schema trainer.
SETTABLE_ROLES = ("ct_loader", "ct_bridge", "ct_ingest")
RUN_ID = "plant-20991231T235959Z"


@pytest.fixture
def app(settings: dict[str, str]) -> Iterator[Conn]:
    """ct_app without any SET ROLE."""
    if not settings.get("PG_APP_PASSWORD", ""):
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn = connect_app(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _rows(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(row) for row in cursor.fetchall()]


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    rows = _rows(conn, sql, params)
    assert len(rows) == 1
    return rows[0][0]


def _denied(conn: Conn, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql)


def test_schema_owner_is_ct_trainer(transaction: Conn) -> None:
    owner = _one(
        transaction,
        "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'trainer'",
    )
    assert owner == "ct_trainer"


def test_ct_app_cannot_use_trainer(app: Conn) -> None:
    assert _one(app, "SELECT has_schema_privilege('ct_app', 'trainer', 'USAGE')") is False
    assert _one(app, "SELECT has_schema_privilege(current_user, 'trainer', 'USAGE')") is False
    for role in SETTABLE_ROLES:
        with app.transaction():
            app.execute(f"SET LOCAL ROLE {role}")
            _denied(app, "SELECT 1 FROM trainer.planted_value")


def test_ct_app_not_member_of_ct_trainer(transaction: Conn) -> None:
    membership = _rows(
        transaction,
        "SELECT u.rolname FROM pg_auth_members AS m "
        "JOIN pg_roles AS r ON r.oid = m.roleid JOIN pg_roles AS u ON u.oid = m.member "
        "WHERE r.rolname = 'ct_trainer'",
    )
    assert membership == [("ct_trainer_login",)]
    assert _one(transaction, "SELECT pg_has_role('ct_app', 'ct_trainer', 'MEMBER')") is False


def test_trainer_login_can_insert_case(transaction: Conn) -> None:
    # The login role is a member of ct_trainer with SET only (no inherited rights).
    flags = _rows(
        transaction,
        "SELECT rolcanlogin, rolsuper FROM pg_roles WHERE rolname = 'ct_trainer_login'",
    )
    assert flags == [(True, False)]
    options = _rows(
        transaction,
        "SELECT m.inherit_option, m.set_option FROM pg_auth_members AS m "
        "JOIN pg_roles AS r ON r.oid = m.roleid JOIN pg_roles AS u ON u.oid = m.member "
        "WHERE r.rolname = 'ct_trainer' AND u.rolname = 'ct_trainer_login'",
    )
    assert options == [(False, True)]

    # Write as ct_trainer (what the login becomes after SET ROLE). Rolled back by the fixture.
    transaction.execute("SET LOCAL ROLE ct_trainer")
    transaction.execute(
        "INSERT INTO trainer.plant_run (run_id, set_name, command, seed_fingerprint, "
        "tolerance_eur, database_name, started_at, status) "
        "VALUES (%s, 'public', 'select', '0123456789abcdef', 1.00, 'controltower', now(), "
        "'running')",
        (RUN_ID,),
    )
    transaction.execute(
        "INSERT INTO trainer.planted_case (set_name, case_id, kind, case_group, expected, targets, "
        "time_window, knowable_at, case_version, selected_by) "
        "VALUES ('public', 'P-TEST-1', 'planted', 'R1', '{}'::jsonb, '{}'::jsonb, 'none', NULL, "
        "'1', %s)",
        (RUN_ID,),
    )
    cases = _one(
        transaction,
        "SELECT count(*) FROM trainer.planted_case WHERE case_id = 'P-TEST-1'",
    )
    assert cases == 1


def test_ct_trainer_cannot_write_catalog(transaction: Conn) -> None:
    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        assert _one(
            transaction,
            "SELECT has_table_privilege('ct_trainer', 'ont.property', %s)",
            (privilege,),
        ) is (privilege == "SELECT"), privilege
    transaction.execute("SET LOCAL ROLE ct_trainer")
    _denied(transaction, "DELETE FROM ont.property WHERE false")
    _denied(transaction, "TRUNCATE ont.property")


def test_migration_idempotent(transaction: Conn, repo_root: Path) -> None:
    sql = (repo_root / "infra" / "postgres" / "migrations" / "0009_trainer.sql").read_text(
        encoding="utf-8"
    )
    transaction.execute(sql)
    transaction.execute(sql)
