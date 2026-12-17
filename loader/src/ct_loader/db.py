"""The loader's database login (Phase 3, task 3.2; ADR-15, ADR-16).

The loader logs in as ct_app, which has no rights of its own on the loader tables. It reaches the
loader role ct_loader with SET ROLE, the same way ct_bridge is reached (migration 0006, section 5).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

import psycopg

from ct_dataplane.db import connect_app, settings


def connect_loader(
    values: Mapping[str, str] | None = None,
) -> psycopg.Connection[tuple[object, ...]]:
    """A connection as ct_loader, in UTC, with autocommit off.

    The SET statements are committed before the function returns. A session SET that stayed in an
    open transaction would be undone by the first rollback, and the connection would silently
    fall back to ct_app.
    """
    conn = connect_app(values or settings())
    try:
        conn.execute("SET ROLE ct_loader")
        conn.execute("SET TIME ZONE 'UTC'")
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


def new_load_id(step: str, now: datetime) -> str:
    """`<step>-<UTC yyyymmddThhmmssZ>`. `now` is injected; a naive value is taken as UTC."""
    if now.utcoffset() is not None:
        now = now.astimezone(UTC)
    return f"{step}-{now:%Y%m%dT%H%M%SZ}"
