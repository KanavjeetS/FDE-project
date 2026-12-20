"""Audit log for every MCP call (PHASE_8_PLAN D6, gate G8.6, task 8.8).

One row per MCP request in kl.query_log, which is append-only (migration 0016 refuses UPDATE,
DELETE and TRUNCATE). The detail is sanitised before it is written: secret-named keys are
redacted, JWT-shaped and Bearer values are redacted wherever they appear, strings are truncated,
and the whole detail is capped in size. A question is recorded as a sha256 digest, never as text.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final, Protocol

from psycopg.types.json import Jsonb

OUTCOMES: Final = frozenset({"ok", "cached", "denied", "error"})
MAX_TEXT: Final = 200
MAX_LIST: Final = 50
MAX_DEPTH: Final = 3
MAX_DETAIL_BYTES: Final = 4096
REDACTED: Final = "[redacted]"
SECRET_KEY: Final = re.compile(
    r"token|secret|passw|pwd|authoriz|credential|api[_-]?key|private", re.IGNORECASE
)
JWT_VALUE: Final = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
BEARER_VALUE: Final = re.compile(r"bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
READER_ROLE: Final = "ct_kl_reader"


@dataclass(frozen=True)
class AuditRow:
    """One request to log. username is None when no identity was verified (a denial)."""

    username: str | None
    tool: str
    outcome: str
    latency_ms: float
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {sorted(OUTCOMES)}, not {self.outcome!r}")


class AuditSink(Protocol):
    def write(self, row: AuditRow) -> None: ...


def question_digest(text: str) -> str:
    """sha256 hex of a question: enough to group repeats in the log, never the text itself."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean_text(text: str) -> str:
    redacted = BEARER_VALUE.sub(REDACTED, JWT_VALUE.sub(REDACTED, text))
    return redacted[:MAX_TEXT]


def _clean_value(value: Any, depth: int) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Mapping):
        if depth + 1 > MAX_DEPTH:
            return "[too deep]"
        return _clean_mapping(value, depth + 1)
    if isinstance(value, list | tuple | frozenset | set):
        items = sorted(value, key=str) if isinstance(value, frozenset | set) else list(value)
        return [_clean_value(item, depth) for item in items[:MAX_LIST]]
    return type(value).__name__


def _clean_mapping(detail: Mapping[Any, Any], depth: int) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in detail.items():
        name = _clean_text(str(key))
        if SECRET_KEY.search(name):
            clean[name] = REDACTED
        else:
            clean[name] = _clean_value(value, depth)
    return clean


def sanitize(detail: Mapping[str, Any]) -> dict[str, Any]:
    """The detail as it may be stored: plain JSON, no secret-named keys, bounded in size."""
    clean = _clean_mapping(detail, 0)
    if len(json.dumps(clean, sort_keys=True)) > MAX_DETAIL_BYTES:
        return {"truncated": True}
    return clean


class MemoryAuditSink:
    """Keeps rows in memory: tests and the offline gate."""

    def __init__(self) -> None:
        self.rows: list[AuditRow] = []

    def write(self, row: AuditRow) -> None:
        self.rows.append(row)


class PgAuditSink:
    """Writes rows to kl.query_log as the reader role (granted INSERT there, nothing else on kl).

    connect() returns a psycopg connection used as a context manager, which commits on success.
    """

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    def write(self, row: AuditRow) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(f"SET LOCAL ROLE {READER_ROLE}")
            cur.execute(
                "INSERT INTO kl.query_log (username, tool, outcome, latency_ms, detail) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    row.username,
                    row.tool[:100],
                    row.outcome,
                    round(row.latency_ms, 3),
                    Jsonb(sanitize(row.detail)),
                ),
            )
