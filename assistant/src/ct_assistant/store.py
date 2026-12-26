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
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import RLock
from typing import Any, Final, Protocol

from psycopg.types.json import Jsonb

PENDING: Final = "PROPOSED"
DISPATCH_PENDING: Final = "DISPATCH_PENDING"
LEASE_SECONDS: Final = 30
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


@dataclass(frozen=True)
class DispatchIntent:
    verdict: Verdict
    signature: str
    body: dict[str, Any]
    wire_sha256: str | None = None


@dataclass(frozen=True)
class DispatchRecord:
    intent: DispatchIntent
    state: str
    attempt: int
    lease_until: datetime
    reason: str = ""


class RunStore(Protocol):
    def save(self, record: RunRecord) -> None: ...

    def get(self, run_id: str) -> RunRecord | None: ...

    def decide(self, run_id: str, status: str, verdict: Verdict) -> bool: ...

    def reserve(self, intent: DispatchIntent) -> DispatchRecord | None: ...

    def dispatch(self, run_id: str) -> DispatchRecord | None: ...

    def retry(self, run_id: str, signature: str) -> DispatchRecord | None: ...

    def settle(self, run_id: str, attempt: int, outcome: str, reason: str = "") -> str: ...


@dataclass
class MemoryRunStore:
    """Runs and verdicts in memory. Enforces the same rules as the database triggers."""

    rows: dict[str, RunRecord] = field(default_factory=dict)
    verdicts: list[Verdict] = field(default_factory=list)
    dispatches: dict[str, DispatchRecord] = field(default_factory=dict)
    lock: Any = field(default_factory=RLock, repr=False)

    def save(self, record: RunRecord) -> None:
        with self.lock:
            if record.run_id in self.rows:
                raise ValueError("a run with this id is already stored")
            self.rows[record.run_id] = deepcopy(record)

    def get(self, run_id: str) -> RunRecord | None:
        with self.lock:
            return deepcopy(self.rows.get(run_id))

    def decide(self, run_id: str, status: str, verdict: Verdict) -> bool:
        with self.lock:
            row = self.rows.get(run_id)
            if row is None or row.status != PENDING or status not in FINAL_STATUSES:
                return False
            self.rows[run_id] = RunRecord(**{**row.__dict__, "status": status})
            self.verdicts.append(verdict)
            return True

    def reserve(self, intent: DispatchIntent) -> DispatchRecord | None:
        with self.lock:
            run_id = intent.verdict.run_id
            row = self.rows.get(run_id)
            if row is None or row.status != PENDING:
                return None
            self.rows[run_id] = RunRecord(**{**row.__dict__, "status": DISPATCH_PENDING})
            record = DispatchRecord(
                deepcopy(intent), "SENDING", 1, datetime.now(UTC) + timedelta(seconds=LEASE_SECONDS)
            )
            self.dispatches[run_id] = record
            return deepcopy(record)

    def dispatch(self, run_id: str) -> DispatchRecord | None:
        with self.lock:
            return deepcopy(self.dispatches.get(run_id))

    def retry(self, run_id: str, signature: str) -> DispatchRecord | None:
        with self.lock:
            rec = self.dispatches.get(run_id)
            if (
                rec is None
                or rec.intent.signature != signature
                or rec.intent.wire_sha256 is None
                or rec.state not in {"SENDING", "UNCERTAIN"}
            ):
                return None
            now = datetime.now(UTC)
            if rec.state == "SENDING" and rec.lease_until > now:
                return None
            claimed = DispatchRecord(
                rec.intent, "SENDING", rec.attempt + 1, now + timedelta(seconds=LEASE_SECONDS)
            )
            self.dispatches[run_id] = claimed
            return deepcopy(claimed)

    def settle(self, run_id: str, attempt: int, outcome: str, reason: str = "") -> str:
        with self.lock:
            rec = self.dispatches[run_id]
            status = self.rows[run_id].status
            if status != DISPATCH_PENDING:
                return status
            if outcome == "ACCEPTED":
                status = "EDITED" if rec.intent.verdict.verdict == "edit" else "APPROVED"
                self.verdicts.append(rec.intent.verdict)
            elif attempt != rec.attempt:
                return status
            elif outcome == "REFUSED" and attempt == 1:
                status = "DISPATCH_REFUSED"
            else:
                outcome = "UNCERTAIN"
            self.rows[run_id] = RunRecord(**{**self.rows[run_id].__dict__, "status": status})
            self.dispatches[run_id] = DispatchRecord(
                rec.intent, outcome, rec.attempt, rec.lease_until, reason
            )
            return status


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

    def reserve(self, intent: DispatchIntent) -> DispatchRecord | None:
        verdict = intent.verdict
        with self._conn() as conn:
            moved = conn.execute(
                _SET_STATUS, {"status": DISPATCH_PENDING, "run_id": verdict.run_id}
            ).rowcount
            if moved != 1:
                return None
            row = conn.execute(
                """INSERT INTO ops.assistant_dispatch
                   (run_id, person, verdict, diff, signature, body, wire_sha256,
                    state, attempt, lease_until)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,'SENDING',1,now()+interval '30 seconds')
                   RETURNING lease_until""",
                (
                    verdict.run_id,
                    verdict.person,
                    verdict.verdict,
                    verdict.diff,
                    intent.signature,
                    Jsonb(intent.body),
                    intent.wire_sha256,
                ),
            ).fetchone()
            return DispatchRecord(intent, "SENDING", 1, row[0])

    @staticmethod
    def _dispatch_row(row: Any, run_id: str) -> DispatchRecord | None:
        if row is None:
            return None
        intent = DispatchIntent(
            Verdict(run_id, row[0], row[1], row[2], None), row[3], dict(row[4]), row[9]
        )
        return DispatchRecord(intent, row[5], row[6], row[7], row[8])

    def dispatch(self, run_id: str) -> DispatchRecord | None:
        with self._conn() as conn:
            row = conn.execute(
                """SELECT person,verdict,diff,signature,body,state,attempt,lease_until,
                          reason,wire_sha256
                   FROM ops.assistant_dispatch WHERE run_id=%s""",
                (run_id,),
            ).fetchone()
        return self._dispatch_row(row, run_id)

    def retry(self, run_id: str, signature: str) -> DispatchRecord | None:
        with self._conn() as conn:
            row = conn.execute(
                """UPDATE ops.assistant_dispatch SET state='SENDING', attempt=attempt+1,
                   lease_until=now()+interval '30 seconds', reason=''
                   WHERE run_id=%s AND signature=%s AND wire_sha256 IS NOT NULL AND
                   (state='UNCERTAIN' OR (state='SENDING' AND lease_until<=now()))
                   RETURNING person,verdict,diff,signature,body,state,attempt,lease_until,
                          reason,wire_sha256""",
                (run_id, signature),
            ).fetchone()
        return self._dispatch_row(row, run_id)

    def settle(self, run_id: str, attempt: int, outcome: str, reason: str = "") -> str:
        with self._conn() as conn:
            status = conn.execute(
                "SELECT status FROM ops.assistant_run WHERE run_id=%s FOR UPDATE", (run_id,)
            ).fetchone()[0]
            if status != DISPATCH_PENDING:
                return str(status)
            row = conn.execute(
                """SELECT person,verdict,diff,signature,body,state,attempt,lease_until,
                          reason,wire_sha256
                   FROM ops.assistant_dispatch WHERE run_id=%s FOR UPDATE""",
                (run_id,),
            ).fetchone()
            rec = self._dispatch_row(row, run_id)
            if rec is None:
                raise RuntimeError("pending run missing dispatch")
            if outcome == "ACCEPTED":
                status = "EDITED" if rec.intent.verdict.verdict == "edit" else "APPROVED"
                verdict = rec.intent.verdict
                conn.execute(
                    _INSERT_VERDICT,
                    {
                        "run_id": run_id,
                        "person": verdict.person,
                        "verdict": verdict.verdict,
                        "diff": verdict.diff,
                        "note": None,
                    },
                )
            elif attempt != rec.attempt:
                return DISPATCH_PENDING
            elif outcome == "REFUSED" and attempt == 1:
                status = "DISPATCH_REFUSED"
            else:
                outcome = "UNCERTAIN"
            conn.execute(
                "UPDATE ops.assistant_dispatch SET state=%s,reason=%s WHERE run_id=%s",
                (outcome, reason, run_id),
            )
            if status != DISPATCH_PENDING:
                conn.execute(
                    "UPDATE ops.assistant_run SET status=%s WHERE run_id=%s "
                    "AND status='DISPATCH_PENDING'",
                    (status, run_id),
                )
            return str(status)
