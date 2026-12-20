"""G6.6: boundaries of the workbench (PHASE_6_PLAN section 2, DESIGN section 8, ADR-15, ADR-7).

- The role ct_web cannot write any table, and has no table privilege on trainer, raw or stg. The
  privilege catalogue is read, and the refusal is also seen live (a DELETE that matches no row is
  still refused for a role without DELETE, and it changes nothing).
- webapi/ has no ERPNext client and no SQL write: an AST scan of its imports and string literals,
  and a text scan for the ERPNext REST path, the ERP_URL setting and the frappe package.
- The browser bundle (web/dist) holds no value of the action bearer, the session secret, the
  database password or an ERPNext key.

Values are never put in a failure message: only the names of the settings.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import psycopg
import pytest

from .support import REPO, ct_web_connection, owner_connection

WRITE_PRIVILEGES: Final[tuple[str, ...]] = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")
ALL_TABLE_PRIVILEGES: Final[tuple[str, ...]] = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
)
DENIED_SCHEMAS: Final[tuple[str, ...]] = ("trainer", "raw", "stg")
TABLE_KINDS: Final[tuple[str, ...]] = ("r", "p", "v", "m", "f")
DML: Final[re.Pattern[str]] = re.compile(
    r"\b(insert\s+into|delete\s+from|truncate\s|update\s+[\w.\"]+\s+set\b)", re.IGNORECASE
)
FORBIDDEN_MODULES: Final[tuple[str, ...]] = (
    "frappe",
    "ct_hooks",
    "ct_actions.erp",
    "ct_actions.catalogue",
    "ct_actions.service",
    "ct_actions.worker",
    "ct_actions.audit_writer",
    "ct_actions.ports",
    "gate5",
)
FORBIDDEN_TEXT: Final[tuple[str, ...]] = ("/api/resource", "ERP_URL")
BUNDLE_SECRETS: Final[tuple[str, ...]] = (
    "ACTIONS_TOKEN",
    "WEBAPI_SESSION_SECRET",
    "PG_APP_PASSWORD",
    "PG_PASSWORD",
    "ERPNEXT_LEARNER1_API_KEY",
    "ERPNEXT_LEARNER1_API_SECRET",
    "ERPNEXT_SERVICE_API_KEY",
    "ERPNEXT_SERVICE_API_SECRET",
)


def _forbidden_module(name: str) -> bool:
    return any(name == module or name.startswith(module + ".") for module in FORBIDDEN_MODULES)


def _webapi_files() -> list[Path]:
    return sorted(
        path
        for path in (REPO / "webapi").rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".toml", ".md"}
        and "__pycache__" not in path.parts
    )


def _python_problems(path: Path) -> list[str]:
    rel = path.relative_to(REPO).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _forbidden_module(alias.name):
                    problems.append(f"{rel}:{node.lineno} imports {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and _forbidden_module(node.module):
            problems.append(f"{rel}:{node.lineno} imports from {node.module}")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and DML.search(node.value)
        ):
            problems.append(f"{rel}:{node.lineno} holds SQL that writes")
    return problems


def _text_problems(path: Path) -> list[str]:
    rel = path.relative_to(REPO).as_posix()
    text = path.read_text(encoding="utf-8", errors="replace")
    problems = [f"{rel} contains {needle}" for needle in FORBIDDEN_TEXT if needle in text]
    if re.search(r"frappe", text, re.IGNORECASE):
        problems.append(f"{rel} mentions frappe")
    return problems


def test_g6_6_ct_web_cannot_write(settings: Mapping[str, str]) -> None:
    conn = owner_connection(settings)
    try:
        rows = conn.execute(
            """
            SELECT n.nspname, c.relname, p.priv
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(%s::text[]) AS p(priv)
            WHERE c.relkind = ANY (%s::"char"[])
              AND n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
              AND has_table_privilege('ct_web', c.oid, p.priv)
            ORDER BY 1, 2, 3
            """,
            (list(WRITE_PRIVILEGES), list(TABLE_KINDS)),
        ).fetchall()
        conn.rollback()
    finally:
        conn.close()
    granted = [f"{schema}.{table} {priv}" for schema, table, priv in rows]
    assert not granted, f"ct_web holds write privileges: {granted[:10]}"


def test_g6_6_ct_web_reads_nothing_in_trainer_raw_stg(settings: Mapping[str, str]) -> None:
    conn = owner_connection(settings)
    try:
        rows = conn.execute(
            """
            SELECT n.nspname, c.relname, p.priv
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            CROSS JOIN unnest(%s::text[]) AS p(priv)
            WHERE n.nspname = ANY (%s::text[])
              AND c.relkind = ANY (%s::"char"[])
              AND has_table_privilege('ct_web', c.oid, p.priv)
            ORDER BY 1, 2, 3
            """,
            (list(ALL_TABLE_PRIVILEGES), list(DENIED_SCHEMAS), list(TABLE_KINDS)),
        ).fetchall()
        conn.rollback()
    finally:
        conn.close()
    granted = [f"{schema}.{table} {priv}" for schema, table, priv in rows]
    assert not granted, f"ct_web has table privileges outside its scope: {granted[:10]}"


def test_g6_6_ct_web_write_is_refused_live(settings: Mapping[str, str]) -> None:
    conn = ct_web_connection(settings)
    try:
        conn.execute("SET ROLE ct_web")
        conn.execute("SELECT count(*) FROM ops.clock").fetchone()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM ops.clock WHERE false")
    finally:
        conn.rollback()
        conn.close()


def test_g6_6_webapi_has_no_erp_client_and_no_sql_write() -> None:
    problems: list[str] = []
    for path in _webapi_files():
        if path.suffix == ".py":
            problems.extend(_python_problems(path))
        problems.extend(_text_problems(path))
    assert not problems, f"webapi/ breaks the boundary: {problems[:10]}"


def test_g6_6_browser_bundle_has_no_token_or_erp_key(settings: Mapping[str, str]) -> None:
    dist = REPO / "web" / "dist"
    if not dist.is_dir():
        pytest.fail("web/dist is missing: run make web-preview (it builds the bundle)")
    blob = b"".join(path.read_bytes() for path in dist.rglob("*") if path.is_file())
    checked = [name for name in BUNDLE_SECRETS if len(settings.get(name, "")) >= 8]
    assert checked, "no secret values to check against (they are set in .env)"
    leaked = [name for name in checked if settings[name].encode("utf-8") in blob]
    assert not leaked, f"the browser bundle contains the value of: {leaked}"
