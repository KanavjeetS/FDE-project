"""Envelope sink and Postgres adapter tests (Phase 1, task 1.8). Fake executors, no database."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from ct_dataplane.envelope import Envelope
from ct_dataplane.pg import PgExecutor
from ct_dataplane.sinks import ACCEPT_SQL, SYNC_ACL_SQL, SqlEnvelopeSink

HASH = "c" * 64


class RecordingDb:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, Sequence[object]]] = []

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        self.calls.append((sql, params))
        return self.rows


def _envelope(**overrides: object) -> Envelope:
    fields: dict[str, object] = {
        "source_system": "tabular",
        "source_uri": "orders.csv",
        "content_hash": HASH,
        "mime_type": "text/csv",
        "ingested_at": datetime(2026, 12, 8, tzinfo=UTC),
        "load_id": "load-1",
        "source_version": "1796467955977366073",
        "modified_at": datetime(2026, 11, 2, 9, 0, tzinfo=UTC),
        "acl_principals": ("group:east", "group:finance"),
        "payload": {"columns": ["order_id"], "rows": [{"order_id": "PO-1"}]},
    }
    fields.update(overrides)
    return Envelope(**fields)  # type: ignore[arg-type]


def test_a_new_version_is_written_with_its_payload_and_every_principal() -> None:
    db = RecordingDb([(7,)])
    assert SqlEnvelopeSink(db).accept(_envelope()) is True
    sql, params = db.calls[0]
    assert sql == ACCEPT_SQL
    assert params[0] == HASH
    assert params[4] == "orders.csv"
    assert json.loads(str(params[11])) == {"columns": ["order_id"], "rows": [{"order_id": "PO-1"}]}
    assert params[12] is None  # blob_ref
    assert params[13] == ["group:east", "group:finance"]


def test_a_known_version_writes_nothing_new_and_returns_false() -> None:
    db = RecordingDb([])
    assert SqlEnvelopeSink(db).accept(_envelope()) is False
    assert [sql for sql, _ in db.calls] == [ACCEPT_SQL, SYNC_ACL_SQL]


def test_a_known_version_takes_the_source_permissions_as_they_are_now() -> None:
    db = RecordingDb([])
    SqlEnvelopeSink(db).accept(_envelope(acl_principals=("group:finance",)))
    _, params = db.calls[1]
    assert params == ("tabular", "orders.csv", HASH, ["group:finance"], ["group:finance"])


def test_a_new_version_does_not_run_the_acl_sync() -> None:
    db = RecordingDb([(7,)])
    SqlEnvelopeSink(db).accept(_envelope())
    assert [sql for sql, _ in db.calls] == [ACCEPT_SQL]


def test_a_blob_envelope_carries_its_reference_and_no_payload() -> None:
    db = RecordingDb([(8,)])
    envelope = _envelope(payload=None, blob_ref="local://inbox/scan.bin", mime_type="image/png")
    assert SqlEnvelopeSink(db).accept(envelope) is True
    _, params = db.calls[0]
    assert params[11] is None
    assert params[12] == "local://inbox/scan.bin"


def test_an_envelope_without_principals_is_never_stored() -> None:
    db = RecordingDb([(9,)])
    with pytest.raises(ValueError, match="without an ACL"):
        SqlEnvelopeSink(db).accept(_envelope(acl_principals=()))
    assert db.calls == []


class FakeCursor:
    def __init__(self, rows: list[tuple[object, ...]], has_result: bool) -> None:
        self._rows = rows
        self.description = [("x",)] if has_result else None
        self.executed: list[tuple[str, Sequence[object]]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Sequence[object] = ()) -> None:
        self.executed.append((sql, params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class FakeConnection:
    def __init__(self, cursor: FakeCursor) -> None:
        self.autocommit = False
        self._cursor = cursor

    def cursor(self) -> FakeCursor:
        return self._cursor


def test_the_adapter_turns_on_autocommit_and_returns_rows() -> None:
    cursor = FakeCursor([(1, "a")], has_result=True)
    connection = FakeConnection(cursor)
    executor = PgExecutor(connection)  # type: ignore[arg-type]
    assert connection.autocommit is True
    assert executor.execute("SELECT 1 AS n, 'a' AS s", ()) == [(1, "a")]


def test_statements_without_rows_return_an_empty_list() -> None:
    cursor = FakeCursor([], has_result=False)
    executor = PgExecutor(FakeConnection(cursor))  # type: ignore[arg-type]
    assert executor.execute("UPDATE t SET x = 1", ()) == []
