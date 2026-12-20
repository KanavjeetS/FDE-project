"""The run store: ops.assistant_run and ops.assistant_feedback (PHASE_7_PLAN D13).

Two implementations of one protocol: `MemoryRunStore` (offline runs and tests) and `PgRunStore`,
which reads and writes through a connection opened as role `ct_assistant_log`. That role may insert
runs and verdicts, and change a run's status once (from PROPOSED). It cannot touch `ont`, and the
tool connection (role `ct_assistant`) has no right on these tables at all.

No function here logs or returns a key, a header or a connection string.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final, Protocol

from psycopg.types.json import Jsonb

PENDING: Final = "PROPOSED"
FINAL_STATUSES: Final = frozenset({"APPROVED", "EDITED", "REJECTED"})


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    exception_id: str | None
    case_ref: str | None
    provider: str
    model: str
    prompt_sha256: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    validation: dict[str, Any]
    status: str
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    latency_ms: int


@dataclass(frozen=True)
class Verdict:
    run_id: str
    person: str
    verdict: str
    diff: str | None
    note: str | None


class RunStore(Protocol):
    def save(self, record: RunRecord) -> None: ...

    def get(self, run_id: str) -> RunRecord | None: ...

    def decide(self, run_id: str, status: str, verdict: Verdict) -> bool: ...


@dataclass
class MemoryRunStore:
    """Runs and verdicts in memory. Enforces the same rules as the database triggers."""

    rows: dict[str, RunRecord] = field(default_factory=dict)
    verdicts: list[Verdict] = field(default_factory=list)

    def save(self, record: RunRecord) -> None:
        if record.run_id in self.rows:
            raise ValueError("a run with this id is already stored")
        self.rows[record.run_id] = record

    def get(self, run_id: str) -> RunRecord | None:
        return self.rows.get(run_id)

    def decide(self, run_id: str, status: str, verdict: Verdict) -> bool:
        row = self.rows.get(run_id)
        if row is None or row.status != PENDING or status not in FINAL_STATUSES:
            return False
        self.rows[run_id] = RunRecord(**{**row.__dict__, "status": status})
        self.verdicts.append(verdict)
        return True


_INSERT_RUN: Final = """
INSERT INTO ops.assistant_run (
    run_id, exception_id, case_ref, provider, model, prompt_sha256, input, output, validation,
    status, tokens_in, tokens_out, cost_usd, latency_ms
) VALUES (
    %(run_id)s, %(exception_id)s, %(case_ref)s, %(provider)s, %(model)s, %(prompt_sha256)s,
    %(input)s, %(output)s, %(validation)s, %(status)s, %(tokens_in)s, %(tokens_out)s,
    %(cost_usd)s, %(latency_ms)s
)
"""
_SELECT_RUN: Final = """
SELECT run_id, exception_id, case_ref, provider, model, prompt_sha256, input, output, validation,
       status, tokens_in, tokens_out, cost_usd, latency_ms
  FROM ops.assistant_run
 WHERE run_id = %(run_id)s
"""
_SET_STATUS: Final = """
UPDATE ops.assistant_run SET status = %(status)s
 WHERE run_id = %(run_id)s AND status = 'PROPOSED'
"""
_INSERT_VERDICT: Final = """
INSERT INTO ops.assistant_feedback (run_id, person, verdict, diff, note)
VALUES (%(run_id)s, %(person)s, %(verdict)s, %(diff)s, %(note)s)
"""


class PgRunStore:
    """The run store on Postgres. `connect` returns a new connection as role ct_assistant_log."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        conn = self._connect()
        try:
            with conn.transaction():
                yield conn
        finally:
            conn.close()

    def save(self, record: RunRecord) -> None:
        params = {
            "run_id": record.run_id,
            "exception_id": record.exception_id,
            "case_ref": record.case_ref,
            "provider": record.provider,
            "model": record.model,
            "prompt_sha256": record.prompt_sha256,
            "input": Jsonb(record.input),
            "output": None if record.output is None else Jsonb(record.output),
            "validation": Jsonb(record.validation),
            "status": record.status,
            "tokens_in": record.tokens_in,
            "tokens_out": record.tokens_out,
            "cost_usd": record.cost_usd,
            "latency_ms": record.latency_ms,
        }
        with self._conn() as conn:
            conn.execute(_INSERT_RUN, params)

    def get(self, run_id: str) -> RunRecord | None:
        with self._conn() as conn:
            row = conn.execute(_SELECT_RUN, {"run_id": run_id}).fetchone()
        if row is None:
            return None
        return RunRecord(
            run_id=row[0],
            exception_id=row[1],
            case_ref=row[2],
            provider=row[3],
            model=row[4],
            prompt_sha256=row[5],
            input=dict(row[6]),
            output=None if row[7] is None else dict(row[7]),
            validation=dict(row[8]),
            status=row[9],
            tokens_in=int(row[10]),
            tokens_out=int(row[11]),
            cost_usd=Decimal(row[12]),
            latency_ms=int(row[13]),
        )

    def decide(self, run_id: str, status: str, verdict: Verdict) -> bool:
        """Move a PROPOSED run to its decision and append the verdict, in one transaction. A run
        that is already decided is not changed and False is returned."""
        if status not in FINAL_STATUSES:
            raise ValueError("a decision is APPROVED, EDITED or REJECTED")
        with self._conn() as conn:
            moved = conn.execute(_SET_STATUS, {"status": status, "run_id": run_id}).rowcount
            if moved != 1:
                return False
            conn.execute(
                _INSERT_VERDICT,
                {
                    "run_id": verdict.run_id,
                    "person": verdict.person,
                    "verdict": verdict.verdict,
                    "diff": verdict.diff,
                    "note": verdict.note,
                },
            )
        return True
