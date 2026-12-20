"""Read-only database access for the tools (PHASE_7_PLAN D5).

Every query runs in a READ ONLY transaction as the `ct_assistant` role, with a 3 second statement
timeout. Only one SELECT or WITH statement is accepted, and any write keyword is refused before a
connection is opened. The rollback and close always run, so no transaction is left open.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

import psycopg

from ct_assistant.config import Settings
from ct_assistant.tools.base import PROVENANCE_CLASSES, Queryable, ToolError

TOOL_ROLE: Final = "ct_assistant"
STATEMENT_TIMEOUT_MS: Final = 3000
_ROLE_PATTERN: Final = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_WRITE_WORDS: Final = re.compile(
    r"\b(insert|update|delete|merge|truncate|drop|alter|create|grant|revoke|copy|call|do|vacuum|"
    r"set|reset|lock|comment|refresh|into|analyze|cluster|reindex|listen|notify)\b",
    re.IGNORECASE,
)


class ReadOnlyViolation(ToolError):
    """A statement is not one plain read. It is refused before any connection is opened."""


def assert_read_only_sql(sql: str) -> None:
    """Refuse anything but one SELECT or WITH statement with no write keyword."""
    body = sql.strip()
    if ";" in body:
        raise ReadOnlyViolation("one statement per query")
    if not body.lower().startswith(("select", "with")):
        raise ReadOnlyViolation("only SELECT or WITH may run")
    if _WRITE_WORDS.search(body) is not None:
        raise ReadOnlyViolation("a write keyword was found")


def as_text(value: object) -> str | None:
    """A database value as the text the model sees. Numbers keep their digits; None stays None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return str(value)


class PgDb:
    """Runs one read at a time through a connection made by `connect`."""

    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        timeout_ms: int = STATEMENT_TIMEOUT_MS,
        role: str = TOOL_ROLE,
    ) -> None:
        if _ROLE_PATTERN.fullmatch(role) is None:
            raise ValueError("the tool role name is not a plain identifier")
        self._connect = connect
        self._timeout_ms = int(timeout_ms)
        self._role = role

    def fetch(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        assert_read_only_sql(sql)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(f"SET LOCAL ROLE {self._role}")
                cur.execute(f"SET LOCAL statement_timeout = '{self._timeout_ms}ms'")
                cur.execute(sql, tuple(params))
                columns = [str(d[0]) for d in cur.description or []]
                return [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
        finally:
            conn.rollback()
            conn.close()


def tool_connection_factory(settings: Settings) -> Callable[[], Any]:
    """A factory of connections as the application login (ct_app). PgDb then takes role
    ct_assistant for each read (SET LOCAL ROLE), so the tool connection holds no write right."""
    kwargs = settings.app_connect_kwargs()

    def connect() -> Any:
        return psycopg.connect(**kwargs)

    return connect


def provenance_map(db: Queryable, object_type: str) -> dict[str, str]:
    """The provenance class of each field of one object type, from the ont.property catalog."""
    rows = db.fetch(
        "SELECT name, provenance_class FROM ont.property WHERE object_type = %s",
        (object_type,),
    )
    catalog: dict[str, str] = {}
    for row in rows:
        provenance = str(row["provenance_class"])
        if provenance not in PROVENANCE_CLASSES:
            raise ToolError(f"unknown provenance class recorded for {object_type}.{row['name']}")
        catalog[str(row["name"])] = provenance
    return catalog
