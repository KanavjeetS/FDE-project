"""Task 8.8: the audit log writer (PHASE_8_PLAN D6, gate G8.6). Offline: fake connections only."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from ct_knowledge.audit import (
    MAX_DETAIL_BYTES,
    MAX_TEXT,
    OUTCOMES,
    AuditRow,
    MemoryAuditSink,
    PgAuditSink,
    question_digest,
    sanitize,
)

JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJjdC1idXllciJ9.c2lnbmF0dXJlLWJ5dGVz"


def test_outcomes_are_the_four_schema_values() -> None:
    assert frozenset({"ok", "cached", "denied", "error"}) == OUTCOMES


def test_audit_row_rejects_an_unknown_outcome() -> None:
    with pytest.raises(ValueError, match="outcome"):
        AuditRow(username=None, tool="ask", outcome="maybe", latency_ms=1.0, detail={})


def test_secret_named_keys_are_redacted_not_copied() -> None:
    clean = sanitize(
        {
            "token": "abc",
            "Authorization": "Bearer abc",
            "db_password": "x",
            "api_key": "k",
            "client_secret": "s",
            "query": "invoices on hold",
        }
    )
    assert clean["token"] == "[redacted]"  # noqa: S105
    assert clean["Authorization"] == "[redacted]"
    assert clean["db_password"] == "[redacted]"  # noqa: S105
    assert clean["api_key"] == "[redacted]"
    assert clean["client_secret"] == "[redacted]"  # noqa: S105
    assert clean["query"] == "invoices on hold"


def test_jwt_and_bearer_values_are_redacted_wherever_they_appear() -> None:
    clean = sanitize({"note": f"call with {JWT} now", "other": "Bearer sometoken123"})
    assert JWT not in json.dumps(clean)
    assert "sometoken123" not in json.dumps(clean)
    assert "[redacted]" in clean["note"]


def test_long_text_is_truncated_and_lists_are_capped() -> None:
    clean = sanitize({"text": "x" * 1000, "items": list(range(500))})
    assert len(clean["text"]) == MAX_TEXT
    assert len(clean["items"]) == 50


def test_decimals_and_nested_mappings_are_plain_json() -> None:
    clean = sanitize({"value": Decimal("12.50"), "inner": {"a": {"b": {"c": {"d": 1}}}}})
    assert clean["value"] == "12.50"
    json.dumps(clean)  # must not raise
    assert clean["inner"]["a"]["b"]["c"] == "[too deep]"


def test_unknown_types_become_their_type_name() -> None:
    class Odd:
        pass

    assert sanitize({"thing": Odd()})["thing"] == "Odd"


def test_oversized_detail_is_replaced_by_a_marker() -> None:
    clean = sanitize({"items": [{"n": "y" * 200, "i": i} for i in range(50)]})
    assert len(json.dumps(clean)) <= MAX_DETAIL_BYTES


def test_question_digest_is_a_stable_sha256_and_never_the_text() -> None:
    digest = question_digest("invoices on hold for V0042")
    assert len(digest) == 64
    assert digest == question_digest("invoices on hold for V0042")
    assert "V0042" not in digest


def test_memory_sink_keeps_rows_in_order() -> None:
    sink = MemoryAuditSink()
    sink.write(AuditRow("ct-buyer", "ask", "ok", 3.5, {"route": "hybrid"}))
    sink.write(AuditRow(None, "tools/call", "denied", 0.2, {"reason": "no_token"}))
    assert [row.outcome for row in sink.rows] == ["ok", "denied"]
    assert sink.rows[0].detail == {"route": "hybrid"}


class FakeCursor:
    def __init__(self, log: list[tuple[str, Any]]) -> None:
        self.log = log

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.log.append((sql, params))


class FakeConnection:
    def __init__(self) -> None:
        self.log: list[tuple[str, Any]] = []
        self.closed = False

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.log)


def test_pg_sink_switches_to_the_reader_role_and_inserts_one_row() -> None:
    conn = FakeConnection()
    sink = PgAuditSink(lambda: conn)
    sink.write(AuditRow("ct-analyst", "query_metric", "ok", 12.25, {"metric": "invoices_on_hold"}))
    statements = [sql for sql, _ in conn.log]
    assert statements[0] == "SET LOCAL ROLE ct_kl_reader"
    assert statements[1].startswith("INSERT INTO kl.query_log")
    params = conn.log[1][1]
    assert params[0] == "ct-analyst"
    assert params[1] == "query_metric"
    assert params[2] == "ok"
    assert conn.closed


def test_pg_sink_never_writes_a_token_even_if_one_is_handed_in() -> None:
    conn = FakeConnection()
    sink = PgAuditSink(lambda: conn)
    sink.write(AuditRow("ct-buyer", "ask", "error", 1.0, {"message": f"bad {JWT}"}))
    serialised = json.dumps([params for _, params in conn.log], default=str)
    assert JWT not in serialised
