"""Postgres connections of the action service (PHASE_5_PLAN A2, section 3).

The service logs in as ct_app, like the loader and the logic layer, and reaches the role ct_actions
with SET ROLE (migration 0012). The SET statements are committed before the connection is returned,
so a later rollback cannot drop back to ct_app. The owner login is used only by the seed.
"""

from __future__ import annotations

import psycopg

from ct_actions.config import Settings, require_value

Connection = psycopg.Connection[tuple[object, ...]]


def connect_actions(settings: Settings) -> Connection:
    """A connection as ct_actions, in UTC, with autocommit off."""
    password = require_value(settings.pg_app_password, "PG_APP_PASSWORD")
    conn = _connect(settings, settings.pg_app_user, password)
    try:
        conn.execute("SET ROLE ct_actions")
        conn.execute("SET TIME ZONE 'UTC'")
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def connect_owner(settings: Settings) -> Connection:
    """The owner login, for the authority seed only. The running service never uses it."""
    password = require_value(settings.pg_owner_password, "PG_PASSWORD")
    conn = _connect(settings, settings.pg_owner_user, password)
    try:
        conn.execute("SET TIME ZONE 'UTC'")
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def _connect(settings: Settings, user: str, password: str) -> Connection:
    conn: Connection = psycopg.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_db,
        user=user,
        password=password,
    )
    return conn
