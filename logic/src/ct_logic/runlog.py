"""The logic run log, ops.logic_run (Phase 4, task 4.3; PHASE_4_PLAN §4, L18)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

import psycopg
from psycopg.types.json import Jsonb

ENGINES: Final[tuple[str, ...]] = ("zen", "reference")
FINAL_STATUSES: Final[tuple[str, ...]] = ("ok", "failed")


def start(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    run_id: str,
    as_of: datetime,
    engine: str,
    rules: Mapping[str, str],
    settings: Mapping[str, object],
    fingerprint: str,
    started_at: datetime,
) -> None:
    """Insert the run as `running`. `rules` maps rule id to its rule_version string."""
    if engine not in ENGINES:
        raise ValueError(f"engine must be one of {', '.join(ENGINES)}")
    conn.execute(
        "INSERT INTO ops.logic_run (run_id, as_of, engine, rules, settings, data_fingerprint, "
        "started_at, status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'running')",
        (
            run_id,
            as_of,
            engine,
            Jsonb(dict(rules)),
            Jsonb(dict(settings)),
            fingerprint,
            started_at,
        ),
    )


def finish(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    run_id: str,
    status: str,
    counts: Mapping[str, object],  # per-rule and per-stage dicts, see PHASE_4_PLAN 6.1 step 10
    export_sha256: str | None,
    finished_at: datetime,
) -> None:
    """Mark a running run as `ok` or `failed`. Only a `running` row can be finished."""
    if status not in FINAL_STATUSES:
        raise ValueError("status must be 'ok' or 'failed'")
    cursor = conn.execute(
        "UPDATE ops.logic_run SET finished_at = %s, status = %s, counts = %s, "
        "export_sha256 = %s WHERE run_id = %s AND status = 'running'",
        (finished_at, status, Jsonb(dict(counts)), export_sha256, run_id),
    )
    if cursor.rowcount != 1:
        raise RuntimeError(f"no running row for {run_id} in ops.logic_run")
