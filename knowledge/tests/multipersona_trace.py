"""Opt-in instrumentation of the synthetic local test, not production instrumentation."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ct_knowledge.audit import AuditRow, PgAuditSink


class TimedAudit(PgAuditSink):
    def __init__(self, connect: Callable[..., Any]) -> None:
        super().__init__(connect)
        self.samples: list[dict[str, Any]] = []

    def write(self, row: AuditRow) -> None:
        start = time.perf_counter_ns()
        super().write(row)
        if row.tool == "ask" and row.outcome in {"ok", "cached"}:
            self.samples.append(
                {
                    "user": row.username,
                    "digest": row.detail["question_sha256"],
                    "outcome": row.outcome,
                    "server_latency_ms": row.latency_ms,
                    "audit_write_duration_ns": time.perf_counter_ns() - start,
                }
            )


def cpu_stat() -> dict[str, int]:
    try:
        return {
            k: int(v)
            for k, v in (
                line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
            )
            if k in {"usage_usec", "nr_throttled", "throttled_usec"}
        }
    except (OSError, ValueError):
        return {}


@contextmanager
def wait_samples(connect: Callable[..., Any], enabled: bool) -> Any:
    """Observe only active wait classes on a new fixture DB; never inspect query SQL."""
    samples: list[dict[str, Any]] = []
    if not enabled:
        yield samples
        return
    stop = threading.Event()
    errors: list[str] = []

    def poll() -> None:
        try:
            with connect() as owner:
                # Each sample needs its own fresh PostgreSQL statistics snapshot.
                owner.autocommit = True
                while not stop.is_set():
                    rows = owner.execute(
                        "SELECT COALESCE(wait_event_type,'running'), count(*) "
                        "FROM pg_stat_activity WHERE datname=current_database() "
                        "AND pid<>pg_backend_pid() AND state='active' GROUP BY 1"
                    ).fetchall()
                    samples.append(
                        {
                            "time_ns": time.perf_counter_ns(),
                            "wait_classes": dict(rows),
                        }
                    )
                    stop.wait(0.01)
        except Exception as exc:
            errors.append(type(exc).__name__)

    thread = threading.Thread(target=poll, daemon=True)
    thread.start()
    try:
        yield samples
    finally:
        stop.set()
        thread.join(timeout=5)
        assert not thread.is_alive() and not errors and samples, errors
