"""Read-only database access for the tools (PHASE_7_PLAN D5), offline with a fake connection."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from ct_assistant.config import ConfigError, Settings
from ct_assistant.tools import db as db_module
from ct_assistant.tools.db import (
    PgDb,
    ReadOnlyViolation,
    as_text,
    assert_read_only_sql,
    provenance_map,
)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM ont.invoice WHERE id = %s",
        "  select id, updated_at FROM ont.invoice",
        "WITH x AS (SELECT 1) SELECT * FROM x",
    ],
)
def test_plain_selects_are_allowed(sql: str) -> None:
    assert_read_only_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ops.assistant_run VALUES (1)",
        "SELECT 1; DELETE FROM ont.invoice",
        "SELECT * FROM ont.invoice; SELECT 2",
        "UPDATE ont.invoice SET on_hold = false",
        "SELECT 1 WHERE 1 = 1 FOR UPDATE; TRUNCATE ont.invoice",
        "TRUNCATE ont.invoice",
        "SET ROLE ct_app",
        "COPY ont.invoice TO '/tmp/x'",
    ],
)
def test_writes_and_multi_statements_are_refused(sql: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_read_only_sql(sql)


class _Cursor:
    def __init__(self, log: list[tuple[str, Any]], rows: list[tuple[Any, ...]]) -> None:
        self._log = log
        self._rows = rows
        self.description: list[tuple[str]] | None = [("id",), ("amount",)]

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._log.append((sql, params))

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Connection:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.log: list[tuple[str, Any]] = []
        self.rows = rows
        self.rolled_back = False
        self.closed = False

    def cursor(self) -> _Cursor:
        return _Cursor(self.log, self.rows)

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def test_pgdb_runs_in_a_read_only_transaction_as_the_tool_role() -> None:
    conn = _Connection(rows=[("inv.1", 12.5)])
    pg = PgDb(lambda: conn, timeout_ms=3000)
    rows = pg.fetch("SELECT id, amount FROM ont.invoice WHERE id = %s", ("inv.1",))
    statements = [sql for sql, _ in conn.log]
    assert statements[0] == "SET TRANSACTION READ ONLY"
    assert statements[1] == "SET LOCAL ROLE ct_assistant"
    assert statements[2] == "SET LOCAL statement_timeout = '3000ms'"
    assert statements[3].startswith("SELECT id, amount FROM ont.invoice")
    assert conn.log[3][1] == ("inv.1",)
    assert rows == [{"id": "inv.1", "amount": 12.5}]
    assert conn.rolled_back and conn.closed


def test_pgdb_refuses_a_write_before_it_connects() -> None:
    calls: list[int] = []

    def connect() -> _Connection:
        calls.append(1)
        return _Connection([])

    with pytest.raises(ReadOnlyViolation):
        PgDb(connect).fetch("DELETE FROM ont.invoice")
    assert calls == []


def test_pgdb_closes_the_connection_when_the_query_fails() -> None:
    class Failing(_Connection):
        def cursor(self) -> _Cursor:
            raise RuntimeError("statement timeout")

    conn = Failing([])
    with pytest.raises(RuntimeError, match="statement timeout"):
        PgDb(lambda: conn).fetch("SELECT 1")
    assert conn.rolled_back and conn.closed


def test_the_connection_factory_logs_in_as_ct_app_and_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_connect(**kwargs: Any) -> _Connection:
        seen.update(kwargs)
        return _Connection([])

    monkeypatch.setattr(db_module.psycopg, "connect", fake_connect)
    settings = Settings.from_env({"PG_APP_PASSWORD": "test-pg-not-real"})
    factory = db_module.tool_connection_factory(settings)
    factory()
    assert seen["user"] == "ct_app"
    assert seen["password"] == "test-pg-not-real"  # noqa: S105 - test double, not a secret
    assert seen["dbname"] == "controltower"
    assert seen["host"] == "localhost"
    assert seen["port"] == 5432


def test_the_connection_factory_refuses_a_blank_application_password() -> None:
    with pytest.raises(ConfigError, match="PG_APP_PASSWORD"):
        db_module.tool_connection_factory(Settings.from_env({}))


class _CatalogDb:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self.rows = rows
        self.params: list[tuple[Any, ...]] = []

    def fetch(self, sql: str, params: Any = ()) -> list[dict[str, Any]]:
        self.params.append(tuple(params))
        return [dict(r) for r in self.rows]


def test_provenance_map_reads_the_catalog_for_one_object_type() -> None:
    db = _CatalogDb([{"name": "amount_eur", "provenance_class": "observed"}])
    assert provenance_map(db, "invoice") == {"amount_eur": "observed"}
    assert db.params == [("invoice",)]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, "true"),
        (False, "false"),
        (12, "12"),
        ("text", "text"),
        (Decimal("1234.50"), "1234.50"),
        (datetime(2018, 2, 17, 8, 15, tzinfo=UTC), "2018-02-17T08:15:00+00:00"),
        (date(2024, 9, 6), "2024-09-06"),
        ({"b": 1, "a": [1]}, '{"a":[1],"b":1}'),
    ],
)
def test_values_travel_as_text(value: Any, expected: str | None) -> None:
    assert as_text(value) == expected
