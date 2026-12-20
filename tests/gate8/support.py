"""Helpers for the Gate 8 suite (task 8.11): database reads, the free port, the audit window.

Nothing here prints a secret. Password values stay in memory and are only compared, never shown.
"""

from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from ct_knowledge.bench.common import BUILD_DIR, EVIDENCE_DIR, password_envs

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
BENCH_JSON: Final = EVIDENCE_DIR / "bench.json"
BENCH_MD: Final = EVIDENCE_DIR / "bench.md"
BUILD_REPORT: Final = BUILD_DIR / "report.md"
BUILD_RESULTS: Final = BUILD_DIR / "results.json"
BENCH_ROW_IDS: Final = ("B0", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8")
TEST_USERS: Final = ("ct-buyer", "ct-analyst")
# Every setting whose name says it holds a credential: database and app passwords, Keycloak and
# bridge client secrets, LLM and ERP API keys, storage keys, tokens and the session secret. A
# value shorter than MIN_SECRET_LENGTH is not scanned, because it would match ordinary text.
SECRET_NAME: Final = re.compile(r"PASSWORD|PASSWD|SECRET|API_KEY|TOKEN|^CT_PW_|_KEY$|_AUTH$")
MIN_SECRET_LENGTH: Final = 6


def rows(conn: Any, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    """Run one read in its own transaction and return every row."""
    with conn.cursor() as cur:
        cur.execute(sql, tuple(params))
        found = cur.fetchall()
    conn.commit()
    return list(found)


def one(conn: Any, sql: str, params: Sequence[Any] = ()) -> Any:
    found = rows(conn, sql, params)
    return found[0][0] if found else None


def count_at_least(
    conn: Any, sql: str, params: Sequence[Any], minimum: int, timeout: float = 15.0
) -> int:
    """Poll a single count until it reaches minimum or the timeout passes.

    The server writes a kl.query_log row after it sends the reply, so a client that has just read a
    reply can query before its row commits. A check waits for the row, up to the timeout.
    """
    deadline = time.monotonic() + timeout
    found = int(one(conn, sql, params) or 0)
    while found < minimum and time.monotonic() < deadline:
        time.sleep(0.2)
        found = int(one(conn, sql, params) or 0)
    return found


def db_now(conn: Any) -> Any:
    """The database clock, so the audit window and the logged_at column use one clock."""
    return one(conn, "SELECT now()")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def password_env_name(username: str) -> str:
    """The env var that holds this test user's password (the name only)."""
    return password_envs()[username]


def has_password(values: dict[str, str], username: str) -> bool:
    return bool(values.get(password_env_name(username), ""))


def passage_hashes(payload: dict[str, Any]) -> list[str]:
    return [str(p.get("content_hash")) for p in payload.get("passages", [])]


def evidence_text() -> str:
    """Every text the bench writes to the evidence folder and the build folder."""
    parts = []
    for path in (BENCH_JSON, BENCH_MD, BUILD_REPORT, BUILD_RESULTS):
        if path.is_file():
            parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


def bench_document() -> dict[str, Any]:
    return dict(json.loads(BENCH_JSON.read_text(encoding="utf-8")))


def secret_names(names: Sequence[str]) -> tuple[str, ...]:
    """The setting names that hold a credential, by name only. Sorted, so reports are stable."""
    return tuple(sorted(name for name in names if SECRET_NAME.search(name)))


def secret_values(values: Mapping[str, str]) -> dict[str, str]:
    """The credential values to scan for, keyed by setting name. Empty and short values are left
    out (see MIN_SECRET_LENGTH). The values stay in memory: callers report names, never values."""
    return {
        name: values[name]
        for name in secret_names(list(values))
        if len(values[name]) >= MIN_SECRET_LENGTH
    }


def leaked_names(text: str, values: Mapping[str, str]) -> list[str]:
    """The setting names whose secret value occurs in text. Names only, so a failure never prints a
    secret."""
    return [name for name, value in secret_values(values).items() if value in text]
