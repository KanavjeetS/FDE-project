"""The logic login and run ids (Phase 4, task 4.3; PHASE_4_PLAN §5.2, L29).

The logic layer logs in as ct_app, like the loader, and reaches the role ct_logic with SET ROLE
(migration 0011). The SET statements are committed before the connection is returned, so a later
rollback cannot silently drop back to ct_app.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import psycopg

from ct_dataplane.db import connect_app, settings


def connect_logic(
    values: Mapping[str, str] | None = None,
) -> psycopg.Connection[tuple[object, ...]]:
    """A connection as ct_logic, in UTC, with autocommit off."""
    conn = connect_app(values if values is not None else settings())
    try:
        conn.execute("SET ROLE ct_logic")
        conn.execute("SET TIME ZONE 'UTC'")
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def new_run_id(now: datetime, taken: Callable[[str], bool]) -> str:
    """`logic-<UTC yyyymmddThhmmssZ>`, with `-n` appended when that id is taken.

    `now` is injected; a naive value is taken as UTC.
    """
    if now.utcoffset() is not None:
        now = now.astimezone(UTC)
    base = f"logic-{now:%Y%m%dT%H%M%SZ}"
    if not taken(base):
        return base
    suffix = 1
    while taken(f"{base}-{suffix}"):
        suffix += 1
    return f"{base}-{suffix}"
