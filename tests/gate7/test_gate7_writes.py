"""G7.8: nothing on the run path can write, and the tool role cannot (PHASE_7_PLAN section 2).

The static half reads the source with `ast` and needs no database. The live half runs the roles
against the dev database as the application login, and skips with a reason when the database or the
PG_APP_PASSWORD value in .env is missing. Every probe runs in a transaction that is always rolled
back, and every write is written with WHERE false, so no row can move even if a grant were wrong.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from ct_assistant.config import Settings

REPO = Path(__file__).resolve().parents[2]
ASSISTANT_SRC = REPO / "assistant" / "src"
RUN_PATH = "ct_assistant.run"
# Nothing reachable from the run path may be one of these, or sit under one of them.
FORBIDDEN = ("ct_assistant.review", "ct_actions", "httpx", "requests")

WRITES_TO_LEARNER_DATA = (
    "INSERT INTO ont.invoice SELECT * FROM ont.invoice WHERE false",
    "UPDATE ont.supplier SET name = name WHERE false",
    "DELETE FROM ont.invoice WHERE false",
    "TRUNCATE ont.invoice",
)
WRITES_TO_RUN_STORE = (
    "UPDATE ops.assistant_run SET status = status WHERE false",
    "DELETE FROM ops.assistant_run WHERE false",
)


def _module_file(name: str) -> Path | None:
    """The source file of an assistant module, or None for anything else (third party, names)."""
    if name != "ct_assistant" and not name.startswith("ct_assistant."):
        return None
    base = ASSISTANT_SRC.joinpath(*name.split("."))
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    candidate = base.with_suffix(".py")
    return candidate if candidate.is_file() else None


def _imported(name: str, path: Path) -> set[str]:
    """Every module a file imports, as absolute names. `from x import y` gives x and x.y."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = package.split(".")
                anchor = anchor[: len(anchor) - (node.level - 1)]
                module = ".".join([*anchor, node.module] if node.module else anchor)
            else:
                module = node.module or ""
            if module:
                found.add(module)
                found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def _reachable_from(start: str) -> set[str]:
    """Every module imported, directly or through other assistant modules, from `start`. The parent
    packages of each module are included, since importing a module runs them first."""
    seen: set[str] = set()
    todo = [start]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        parts = name.split(".")
        todo.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        path = _module_file(name)
        if path is not None:
            todo.extend(_imported(name, path))
    return seen


def _forbidden(names: set[str]) -> list[str]:
    return sorted(
        name for name in names if any(name == f or name.startswith(f + ".") for f in FORBIDDEN)
    )


# 1. Static: the run path cannot reach the review module, the action client or an HTTP library ----


def test_the_run_path_is_walked_from_its_real_entry_module() -> None:
    reached = _reachable_from(RUN_PATH)
    # run.py imports these itself; if the walk misses them it is not following imports.
    for module in ("ct_assistant.schema", "ct_assistant.store", "ct_assistant.untrusted"):
        assert module in reached, module


def test_nothing_reachable_from_the_run_path_imports_review_actions_or_http() -> None:
    assert _forbidden(_reachable_from(RUN_PATH)) == []


def test_the_import_walk_would_see_a_forbidden_import(tmp_path: Path) -> None:
    """A control: the same walk flags a module that imports the action client or httpx."""
    module = tmp_path / "__init__.py"
    module.write_text("import httpx\nfrom ct_actions import service\n", encoding="utf-8")
    flagged = _forbidden(_imported("ct_assistant", module))
    assert "httpx" in flagged
    assert "ct_actions" in flagged


def test_no_module_of_the_package_imports_the_action_service_package() -> None:
    """The action service is reached only over HTTP (review.py posts to the ingress), so no
    module of ct_assistant imports the ct_actions package itself."""
    importers = sorted(
        str(path.relative_to(ASSISTANT_SRC))
        for path in ASSISTANT_SRC.rglob("*.py")
        if any(
            name == "ct_actions" or name.startswith("ct_actions.")
            for name in _imported(_name_of(path), path)
        )
    )
    assert importers == []


def _name_of(path: Path) -> str:
    relative = path.relative_to(ASSISTANT_SRC).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


# 2. Live: the database refuses writes to the tool role and the run path's role --------------------


def _live_settings(settings: dict[str, str]) -> Settings:
    cfg = Settings.from_env(settings)
    if cfg.pg_app_password is None:
        pytest.skip("PG_APP_PASSWORD is not in .env: run make env and make db-migrate")
    return cfg


@pytest.fixture
def app_conn(settings: dict[str, str]) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """One connection as the application login (ct_app). Every probe rolls back."""
    cfg = _live_settings(settings)
    try:
        conn: psycopg.Connection[tuple[object, ...]] = psycopg.connect(**cfg.app_connect_kwargs())
    except psycopg.OperationalError:
        pytest.skip("Postgres is not reachable or refused the application login")
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def attempt(conn: psycopg.Connection[Any], role: str, sql: str) -> str | None:
    """Run `sql` as `role` in one transaction that is always rolled back. Returns the name of the
    database error the statement raised, or None when it ran. `role` is a name from this file."""
    conn.rollback()
    try:
        conn.execute(f"SET LOCAL ROLE {role}")
        conn.execute(sql)
        return None
    except psycopg.Error as exc:
        return type(exc).__name__
    finally:
        conn.rollback()


@pytest.mark.parametrize("sql", WRITES_TO_LEARNER_DATA)
def test_the_tool_role_cannot_write_learner_data(app_conn: Any, sql: str) -> None:
    assert attempt(app_conn, "ct_assistant", sql) == "InsufficientPrivilege", sql


@pytest.mark.parametrize("sql", WRITES_TO_RUN_STORE)
def test_the_tool_role_cannot_write_the_run_store(app_conn: Any, sql: str) -> None:
    assert attempt(app_conn, "ct_assistant", sql) == "InsufficientPrivilege", sql


def test_the_tool_role_cannot_read_the_run_store(app_conn: Any) -> None:
    sql = "SELECT count(*) FROM ops.assistant_run"
    assert attempt(app_conn, "ct_assistant", sql) == "InsufficientPrivilege"


def test_the_tool_role_cannot_read_any_table_outside_its_schemas(app_conn: Any) -> None:
    """Found by the catalogue, not by name: any table outside ont, feat and ops is refused."""
    app_conn.rollback()
    found = app_conn.execute(
        "SELECT n.nspname || '.' || c.relname FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relkind = 'r' AND left(n.nspname, 3) <> 'pg_'"
        " AND n.nspname NOT IN ('ont', 'feat', 'ops', 'public', 'information_schema')"
        " ORDER BY 1 LIMIT 1"
    ).fetchall()
    app_conn.rollback()
    if not found:
        pytest.skip("the database holds no table outside the tool role's schemas")
    qualified = str(found[0][0])
    # The name comes from the catalogue above, never from input; the role is refused before a read.
    sql = f"SELECT count(*) FROM {qualified}"  # noqa: S608
    assert attempt(app_conn, "ct_assistant", sql) == "InsufficientPrivilege"


def test_the_tool_transaction_is_read_only_even_where_a_write_would_be_granted(
    app_conn: Any,
) -> None:
    """PgDb opens each read as SET TRANSACTION READ ONLY, then takes ct_assistant. A write in that
    transaction is refused by the transaction itself."""
    app_conn.rollback()
    try:
        app_conn.execute("SET TRANSACTION READ ONLY")
        app_conn.execute("SET LOCAL ROLE ct_assistant")
        with pytest.raises(psycopg.Error) as refused:
            app_conn.execute("CREATE TEMP TABLE gate7_probe (x integer)")
        assert type(refused.value).__name__ == "ReadOnlySqlTransaction"
    finally:
        app_conn.rollback()


def test_the_log_role_cannot_read_learner_data(app_conn: Any) -> None:
    sql = "SELECT count(*) FROM ont.invoice"
    assert attempt(app_conn, "ct_assistant_log", sql) == "InsufficientPrivilege"
