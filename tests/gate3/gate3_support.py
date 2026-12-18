"""Helpers shared by the Gate 3 modules (task 3.22). Nothing here writes to a database or to ERPNext."""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Final

import psycopg
import pytest

Conn = psycopg.Connection[tuple[object, ...]]

REPO: Final[Path] = Path(__file__).resolve().parents[2]
WORK: Final[Path] = REPO / "data" / "work"
SAMPLE: Final[Path] = WORK / "sample.jsonl"
# D13 fallback (docs/DECISIONS.md ADR-18): the sample has 500 purchase orders, not 1,500.
SAMPLE_SIZE: Final[int] = 500
BACKUPS: Final[Path] = WORK / "backups"
MANIFEST: Final[Path] = BACKUPS / "manifest.jsonl"
INPUT: Final[Path] = WORK / "projection" / "input.jsonl"
GOLDEN_SITE: Final[str] = "golden.localhost"
LEARNER_SITE: Final[str] = "learner1.localhost"
PROVENANCE_YAML: Final[Path] = REPO / "packs" / "p2p" / "provenance.yaml"

# Tables of schema ont that are not object types (provenance.py NON_OBJECT_TABLES).
NON_OBJECT_TABLES: Final[frozenset[str]] = frozenset({"property", "event_object", "external_id"})


def rows(conn: Conn, sql: str, params: Any = ()) -> list[tuple[Any, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        return [tuple(row) for row in cursor.fetchall()]


def one(conn: Conn, sql: str, params: Any = ()) -> Any:
    found = rows(conn, sql, params)
    assert len(found) == 1, f"expected one row, got {len(found)}"
    return found[0][0]


def planted_table_exists(conn: Conn) -> bool:
    return bool(one(conn, "SELECT to_regclass('trainer.planted_value') IS NOT NULL"))


def planted_insert_filter(conn: Conn, alias: str, table: str) -> str:
    """SQL that keeps only rows the planter did not insert (trainer.planted_value, op 'insert').

    The planter adds a few rows to ont after build-ont (ADR-17); they are not part of the BPI
    counts of the plan, so the counts are taken without them. Empty if nothing was planted.
    """
    if not planted_table_exists(conn):
        return "true"
    return (
        f"NOT EXISTS (SELECT 1 FROM trainer.planted_value AS v WHERE v.op = 'insert' "  # noqa: S608
        f"AND v.table_name = 'ont.{table}' AND v.object_key = {alias}.id)"
    )


def planted_touched_filter(conn: Conn, alias: str, table: str) -> str:
    """SQL that keeps only ont rows the planter touched by no op (trainer.planted_value, any op).

    The planter changes some BPI rows on purpose (ts_quality, occurred_at; ADR-17 item 3). A test
    that compares ont with stg leaves those rows out of both sides. Empty if nothing was planted.
    """
    if not planted_table_exists(conn):
        return "true"
    return (
        "NOT EXISTS (SELECT 1 FROM trainer.planted_value AS v "  # noqa: S608
        f"WHERE v.table_name = 'ont.{table}' AND v.object_key = {alias}.id)"
    )


def planted_touched_source_filter(conn: Conn, alias: str) -> str:
    """SQL on stg.bpi_event (as `alias`) that keeps only events whose ont row the planter touched
    by no op (ADR-17 item 3). The counterpart of planted_touched_filter for the stg side."""
    if not planted_table_exists(conn):
        return "true"
    return (
        "NOT EXISTS (SELECT 1 FROM ont.process_event AS p "  # noqa: S608
        "JOIN trainer.planted_value AS v ON v.object_key = p.id "
        "AND v.table_name = 'ont.process_event' "
        f"WHERE p._src_system = 'bpi' AND p._src_record_id = {alias}.event_id)"
    )


def sample_lines() -> list[dict[str, Any]]:
    if not SAMPLE.is_file():
        pytest.skip("data/work/sample.jsonl is missing: run make sample")
    return [json.loads(x) for x in SAMPLE.read_text(encoding="utf-8").splitlines() if x.strip()]


def provenance_triples() -> set[tuple[str, str, str]]:
    """(table, column, class) of every property and link in packs/p2p/provenance.yaml."""
    table = ""
    found: set[tuple[str, str, str]] = set()
    for line in PROVENANCE_YAML.read_text(encoding="utf-8").splitlines():
        head = re.match(r"^    table: (\w+)$", line)
        if head:
            table = head.group(1)
            continue
        entry = re.match(r"^\s+\w+: \{column: (\w+),.*class: (\w+)\}$", line)
        if entry and table:
            found.add((table, entry.group(1), entry.group(2)))
    return found


# --- ERPNext (read only, through bench in the backend container) ---------------------------------

COMPOSE: Final[tuple[str, ...]] = (
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/docker-compose.yml",
    "--profile",
    "core",
    "--profile",
    "erp",
)


def projection_running() -> bool:
    """True while `python -m ct_loader.project` is running (a parallel projection)."""
    result = subprocess.run(["pgrep", "-f", "ct_loader.project"], capture_output=True, check=False)
    return result.returncode == 0 and bool(result.stdout.strip())


def bench_value(site: str, method: str, kwargs: dict[str, object], timeout: int = 900) -> Any:
    """`bench --site SITE execute METHOD --kwargs ...`; the last stdout line parsed as a literal.

    Skips the test when the stack, the container or the site is not there. Exit codes only.
    """
    argv = [
        *COMPOSE,
        "exec",
        "-T",
        "backend",
        "bench",
        "--site",
        site,
        "execute",
        method,
        "--kwargs",
        repr(kwargs),
    ]
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, check=False, cwd=REPO, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"cannot run docker compose ({type(exc).__name__}): ERPNext is not reachable")
    if result.returncode != 0:
        pytest.skip(f"bench {method} on {site} exited {result.returncode}: stack or site is absent")
    lines = [x for x in result.stdout.splitlines() if x.strip()]
    if not lines:
        pytest.skip(f"bench {method} printed nothing")
    try:
        return json.loads(lines[-1])
    except ValueError:
        return ast.literal_eval(lines[-1])
