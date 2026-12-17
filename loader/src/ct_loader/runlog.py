"""The run log: one ops.load_run row per loader run (Phase 3, task 3.2; migration 0007, section 6).

start and finish only execute statements. The caller commits them with the work they describe, so a
run that fails before its commit leaves no finished row behind.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

import psycopg
from psycopg.types.json import Jsonb

FINISH_STATUSES: Final[tuple[str, ...]] = ("ok", "failed")


@dataclass(frozen=True)
class TableCounts:
    """What one statement did to one table. `stale` counts target rows the source no longer has."""

    inserted: int
    updated: int
    unchanged: int
    stale: int = 0


def start(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    step: str,
    load_id: str,
    started_at: datetime,
    source_system: str | None = None,
    file_sha256: str | None = None,
) -> None:
    """Insert the row of a run that is starting (status 'running')."""
    conn.execute(
        "INSERT INTO ops.load_run (load_id, step, source_system, file_sha256, started_at, status) "
        "VALUES (%s, %s, %s, %s, %s, 'running')",
        (load_id, step, source_system, file_sha256, started_at),
    )


def finish(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    load_id: str,
    status: str,
    counts: Mapping[str, TableCounts],
    finished_at: datetime,
) -> None:
    """Close a running row with its status and per-table counts (ok or failed)."""
    if status not in FINISH_STATUSES:
        raise ValueError(f"a finished run is 'ok' or 'failed', not {status!r}")
    body = {
        table: {
            "inserted": count.inserted,
            "updated": count.updated,
            "unchanged": count.unchanged,
            "stale": count.stale,
        }
        for table, count in counts.items()
    }
    result = conn.execute(
        "UPDATE ops.load_run SET finished_at = %s, status = %s, counts = %s "
        "WHERE load_id = %s AND status = 'running'",
        (finished_at, status, Jsonb(body), load_id),
    )
    if result.rowcount != 1:
        raise RuntimeError(f"no running ops.load_run row with load id {load_id!r}")


def is_noop(counts: Mapping[str, TableCounts]) -> bool:
    """True when no table gained or changed a row (stale rows do not count as a change)."""
    return all(count.inserted == 0 and count.updated == 0 for count in counts.values())


def format_counts(counts: Mapping[str, TableCounts]) -> str:
    """One line per table, sorted by table name; every loader CLI prints this."""
    return "\n".join(
        f"{table} inserted={count.inserted} updated={count.updated} "
        f"unchanged={count.unchanged} stale={count.stale}"
        for table, count in sorted(counts.items())
    )
