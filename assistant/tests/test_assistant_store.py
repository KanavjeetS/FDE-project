"""The run store: the memory store's rules and the Postgres store's statements, on a fake
connection (task 7.8, 7.9). No database is needed."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from ct_assistant import store as store_mod
from ct_assistant.store import MemoryRunStore, PgRunStore, RunRecord, Verdict

RUN_ID = "ar-0123456789abcdef01234567"


def _record(status: str = "PROPOSED", output: dict[str, Any] | None = None) -> RunRecord:
    return RunRecord(
        run_id=RUN_ID,
        exception_id="exc.r1.inv.bpi.1001",
        case_ref=None,
        provider="fake",
        model="claude-sonnet-5-5",
        prompt_sha256="a" * 64,
        input={"request": {}},
        output=output,
        validation={"ok": True},
        status=status,
        tokens_in=10,
        tokens_out=5,
        cost_usd=Decimal("0.013"),
        latency_ms=7,
    )


def _verdict(verdict: str = "approve") -> Verdict:
    return Verdict(run_id=RUN_ID, person="analyst.one", verdict=verdict, diff=None, note=None)


class FakeCursor:
    def __init__(self, row: tuple[Any, ...] | None, rowcount: int) -> None:
        self._row = row
        self.rowcount = rowcount

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class FakeConn:
    def __init__(
        self, row: tuple[Any, ...] | None = None, rowcount: int = 1, fail: bool = False
    ) -> None:
        self.row = row
        self.rowcount = rowcount
        self.fail = fail
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.committed = False

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield
        self.committed = True

    def execute(self, sql: str, params: dict[str, Any]) -> FakeCursor:
        self.executed.append((sql, params))
        if self.fail:
            raise RuntimeError("the database refused")
        return FakeCursor(self.row, self.rowcount)

    def close(self) -> None:
        self.closed = True


def _pg(conn: FakeConn) -> PgRunStore:
    return PgRunStore(lambda: conn)


# ---- memory store -------------------------------------------------------------------------------


def test_memory_store_keeps_a_run_once() -> None:
    mem = MemoryRunStore()
    mem.save(_record())
    assert mem.get(RUN_ID) is not None
    with pytest.raises(ValueError):
        mem.save(_record())


def test_memory_store_decides_only_a_pending_run_once() -> None:
    mem = MemoryRunStore()
    mem.save(_record())
    assert mem.decide(RUN_ID, "APPROVED", _verdict()) is True
    assert mem.get(RUN_ID).status == "APPROVED"  # type: ignore[union-attr]
    assert mem.decide(RUN_ID, "REJECTED", _verdict("reject")) is False
    assert [v.verdict for v in mem.verdicts] == ["approve"]


def test_memory_store_refuses_a_non_final_status_and_an_unknown_run() -> None:
    mem = MemoryRunStore()
    mem.save(_record())
    assert mem.decide(RUN_ID, "PROPOSED", _verdict()) is False
    assert mem.decide("ar-ffffffffffffffffffffffff", "APPROVED", _verdict()) is False
    assert mem.get("ar-ffffffffffffffffffffffff") is None


# ---- postgres store -----------------------------------------------------------------------------


def test_save_inserts_the_run_with_json_wrapped_and_closes_the_connection() -> None:
    conn = FakeConn()
    _pg(conn).save(_record(output={"diagnosis": "x"}))
    sql, params = conn.executed[0]
    assert "INSERT INTO ops.assistant_run" in sql
    assert isinstance(params["input"], Jsonb)
    assert isinstance(params["output"], Jsonb)
    assert params["cost_usd"] == Decimal("0.013")
    assert conn.committed and conn.closed


def test_save_stores_a_blocked_run_with_no_output() -> None:
    conn = FakeConn()
    _pg(conn).save(_record(status="BLOCKED", output=None))
    assert conn.executed[0][1]["output"] is None


def test_get_reads_a_row_back_into_a_record() -> None:
    row = (
        RUN_ID,
        "exc.r1.inv.bpi.1001",
        None,
        "fake",
        "claude-sonnet-5-5",
        "a" * 64,
        {"request": {}},
        {"diagnosis": "x"},
        {"ok": True},
        "PROPOSED",
        10,
        5,
        "0.013",
        7,
    )
    got = _pg(FakeConn(row=row)).get(RUN_ID)
    assert got is not None
    assert got.cost_usd == Decimal("0.013")
    assert got.output == {"diagnosis": "x"}
    assert got.status == "PROPOSED"


def test_get_of_an_unknown_run_is_none_and_still_closes() -> None:
    conn = FakeConn(row=None)
    assert _pg(conn).get(RUN_ID) is None
    assert conn.closed


def test_decide_moves_the_run_and_appends_the_verdict_in_one_transaction() -> None:
    conn = FakeConn(rowcount=1)
    assert _pg(conn).decide(RUN_ID, "APPROVED", _verdict()) is True
    assert "UPDATE ops.assistant_run" in conn.executed[0][0]
    assert "INSERT INTO ops.assistant_feedback" in conn.executed[1][0]
    assert conn.committed and conn.closed


def test_decide_on_a_run_already_decided_writes_no_verdict() -> None:
    conn = FakeConn(rowcount=0)
    assert _pg(conn).decide(RUN_ID, "APPROVED", _verdict()) is False
    assert len(conn.executed) == 1


def test_decide_refuses_a_status_that_is_not_final() -> None:
    conn = FakeConn()
    with pytest.raises(ValueError):
        _pg(conn).decide(RUN_ID, "PROPOSED", _verdict())
    assert conn.executed == []


def test_a_failing_statement_still_closes_the_connection() -> None:
    conn = FakeConn(fail=True)
    with pytest.raises(RuntimeError):
        _pg(conn).save(_record())
    assert conn.closed


def test_the_protocol_names_the_three_operations() -> None:
    assert callable(store_mod.MemoryRunStore.save)
    assert callable(store_mod.PgRunStore.decide)
