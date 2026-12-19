"""Helpers shared by the Gate 4 modules (PHASE_4_PLAN section 9.1, task 4.21).

Nothing here writes to a database or to a file. The run outputs under data/work/logic and
data/work/models are made by `make gate4`, `make leadtime` and `make logic-report`. A test that
needs one of them skips and names the command that makes it; a missing file or row never fails.
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest

Conn = psycopg.Connection[tuple[object, ...]]

REPO: Final[Path] = Path(__file__).resolve().parents[2]
WORK: Final[Path] = REPO / "data" / "work"
LOGIC_WORK: Final[Path] = WORK / "logic"
MODELS_WORK: Final[Path] = WORK / "models"
LOGIC_DIR: Final[Path] = REPO / "logic"
RULES_DIR: Final[Path] = LOGIC_DIR / "rules"
CONFIG_DIR: Final[Path] = LOGIC_DIR / "config"
SPECS_DIR: Final[Path] = LOGIC_DIR / "src" / "ct_logic" / "specs"
DECISIONS: Final[Path] = REPO / "docs" / "DECISIONS.md"
PYPROJECT: Final[Path] = REPO / "pyproject.toml"

# PHASE_4_PLAN section 5.1 (types.py). The suite encodes the plan's values, not the code's.
RULE_IDS: Final[tuple[str, ...]] = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1")
END_OF_TIME: Final = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
ACTIVE_STATUSES: Final[tuple[str, ...]] = ("OPEN", "ASSIGNED", "SNOOZED")
SYNTHETIC_CLASSES: Final[frozenset[str]] = frozenset({"synthetic", "assigned_for_teaching"})
GATE4_EXPORTS: Final[tuple[str, ...]] = (
    "gate4-noer.jsonl",
    "gate4-a.jsonl",
    "gate4-b.jsonl",
    "gate4-ref.jsonl",
)
MAKE_GATE4: Final = "make gate4"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_file(path: Path, command: str) -> Path:
    """The file, or a skip that names the command which writes it."""
    if not path.is_file():
        pytest.skip(f"{path.relative_to(REPO).as_posix()} is missing: run {command}")
    return path


def rows(conn: Conn, sql: str, params: Any = ()) -> list[tuple[Any, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(row) for row in cursor.fetchall()]


def one(conn: Conn, sql: str, params: Any = ()) -> Any:
    found = rows(conn, sql, params)
    assert len(found) == 1, f"expected one row, got {len(found)}"
    return found[0][0]


def dict_rows(conn: Conn, sql: str, params: Any = ()) -> list[dict[str, Any]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        names = [column.name for column in cursor.description or []]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def table_exists(conn: Conn, qualified: str) -> bool:
    return bool(one(conn, "SELECT to_regclass(%s) IS NOT NULL", (qualified,)))


def require_table(conn: Conn, qualified: str, command: str) -> None:
    if not table_exists(conn, qualified):
        pytest.skip(f"table {qualified} does not exist: run {command}")


def require_end_run(conn: Conn) -> None:
    """Skip unless an ok logic run at the end of the data is recorded (ops.logic_run)."""
    require_table(conn, "ops.logic_run", "make db-migrate")
    ok_runs = one(
        conn,
        "SELECT count(*) FROM ops.logic_run WHERE as_of = %s AND status = 'ok'",
        (END_OF_TIME,),
    )
    if ok_runs == 0:
        pytest.skip(f"no ok logic run at the end of the data is recorded: run {MAKE_GATE4}")


def sim_loaded(conn: Conn) -> bool:
    """True when the simulated P2P log is in ont (sim_p2p rows of the invoice table)."""
    return bool(one(conn, "SELECT count(*) FROM ont.invoice WHERE _src_system = 'sim'"))


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def jdm_table(rule_id: str) -> dict[str, Any]:
    """The decision table of logic/rules/<rule>.json (one decisionTableNode per rule file)."""
    document = load_json(RULES_DIR / f"{rule_id.lower()}.json")
    tables = [node["content"] for node in document["nodes"] if node["type"] == "decisionTableNode"]
    assert len(tables) == 1, f"{rule_id}: expected one decision table, found {len(tables)}"
    table: dict[str, Any] = tables[0]
    return table


def jdm_input_fields(rule_id: str) -> tuple[str, ...]:
    return tuple(str(column["field"]) for column in jdm_table(rule_id)["inputs"])


def tracked_python_files() -> list[Path] | None:
    """Python files tracked by git in this repository, or None when git cannot list them."""
    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO), "ls-files", "-z", "--", "*.py"],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return [REPO / name for name in result.stdout.decode("utf-8").split("\0") if name]


def imported_modules(tree: ast.AST) -> set[str]:
    """Every module an import statement names, including `from pkg import mod` as pkg.mod."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def matching_modules(modules: Iterable[str], prefixes: Iterable[str]) -> set[str]:
    """The modules equal to, or below, one of the prefixes (`urllib.request` matches itself)."""
    prefix_list = tuple(prefixes)
    return {
        module
        for module in modules
        if any(module == prefix or module.startswith(prefix + ".") for prefix in prefix_list)
    }
