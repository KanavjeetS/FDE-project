"""Scratch database for the logic layer (Phase 4, task 4.7).

The live logic tests never touch the dev database. `infra/scripts/scratch_logic_db.sh create`
builds the template ct_logic_scratch_tpl (init, every migration, the ont_logic.sql fixture).
Each test module copies it to ct_logic_scratch and drops that copy afterwards.

Skipped unless CT_LOGIC_SCRATCH=1, so `make test` on a machine without the scratch template stays
green. Passwords come from the settings fixture (.env, overridden by the process environment) and
are never printed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest

SCRATCH = "ct_logic_scratch"
TEMPLATE = "ct_logic_scratch_tpl"
SKIP_REASON = "set CT_LOGIC_SCRATCH=1 and run infra/scripts/scratch_logic_db.sh create"
Conn = psycopg.Connection[tuple[object, ...]]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("CT_LOGIC_SCRATCH") == "1":
        return
    skip = pytest.mark.skip(reason=SKIP_REASON)
    for item in items:
        if "tests/smoke/logic" in str(item.fspath).replace("\\", "/"):
            item.add_marker(skip)


def _admin(settings: dict[str, str]) -> Conn:
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname="postgres",
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
        autocommit=True,
    )
    return conn


@pytest.fixture(scope="module")
def scratch_db(settings: dict[str, str]) -> Iterator[str]:
    """Copy the template to ct_logic_scratch for this module, and drop the copy afterwards."""
    admin = _admin(settings)
    try:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {SCRATCH} TEMPLATE {TEMPLATE}")
        admin.execute(f"GRANT CONNECT ON DATABASE {SCRATCH} TO ct_app")
        yield SCRATCH
    finally:
        admin.execute(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE)")
        admin.close()


@pytest.fixture(scope="module")
def owner_conn(scratch_db: str, settings: dict[str, str]) -> Iterator[Conn]:
    """The owner login on the scratch copy (DDL and grant checks). Rolled back after each test."""
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=scratch_db,
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def logic_conn(scratch_db: str, settings: dict[str, str]) -> Iterator[Conn]:
    """ct_app with SET ROLE ct_logic, the role the logic layer runs as. Rolled back per test."""
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=scratch_db,
        user=settings.get("PG_APP_USER", "ct_app"),
        password=settings["PG_APP_PASSWORD"],
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET ROLE ct_logic")
        yield conn
    finally:
        conn.rollback()
        conn.close()
