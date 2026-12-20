"""G8.6: every MCP call has a kl.query_log row; no token, password or key in logs, rows or report.

The window is the database clock from before the first call, so only rows written by these calls are
counted. Secret checks compare values from .env in memory and never print them: a failure names the
env var, not the value.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from gate8.support import (
    count_at_least,
    db_now,
    evidence_text,
    leaked_names,
    rows,
    secret_values,
)

BUYER = "ct-buyer"
JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}")


def test_each_tool_call_writes_one_audit_row(gateway: Any, owner_conn: Any) -> None:
    since = db_now(owner_conn)
    question = f"Which documents describe purchase order approval {uuid.uuid4().hex}?"

    gateway.payload(BUYER, "search_documents", {"query": "purchase order approval", "k": 3})
    gateway.payload(BUYER, "get_object", {"kind": "supplier", "key": "vendorID_0457"})
    gateway.payload(BUYER, "list_sources", {})
    gateway.ask(BUYER, question)
    gateway.call(None, "list_sources", {})  # refused: no token, so one denied row with no user

    # The server writes each row after it sends the reply, so wait for the last rows to commit.
    count_at_least(
        owner_conn,
        "SELECT count(*) FROM kl.query_log WHERE logged_at >= %s AND username = %s "
        "AND outcome IN ('ok', 'cached') AND tool IN "
        "('search_documents', 'get_object', 'list_sources', 'ask')",
        (since, BUYER),
        4,
    )
    count_at_least(
        owner_conn,
        "SELECT count(*) FROM kl.query_log WHERE logged_at >= %s AND username IS NULL "
        "AND outcome = 'denied'",
        (since,),
        1,
    )
    logged = rows(
        owner_conn,
        "SELECT username, tool, outcome, latency_ms FROM kl.query_log "
        "WHERE logged_at >= %s ORDER BY query_id",
        (since,),
    )
    # Only the four calls this test makes count here. tools/list and refused calls are logged too,
    # but they are not among them, so they are filtered out rather than failing the order check.
    answered = ("search_documents", "get_object", "list_sources", "ask")
    buyer_tools = [
        tool
        for username, tool, outcome, _ in logged
        if username == BUYER and tool in answered and outcome in ("ok", "cached")
    ]
    denied = [outcome for username, _, outcome, _ in logged if username is None]

    assert buyer_tools == list(answered), (
        f"each of the four successful calls must have exactly one row, in order: got {buyer_tools}"
    )
    assert all(latency is not None for _, _, _, latency in logged), "every row needs a latency"
    assert denied == ["denied"], "the refused call must be one denied row with no user"


def test_no_token_or_password_is_in_the_audit_rows(
    owner_conn: Any, kl_values: dict[str, str]
) -> None:
    logged = rows(
        owner_conn,
        "SELECT coalesce(username, ''), tool, outcome, detail::text FROM kl.query_log",
    )
    text = "\n".join(" ".join(str(part) for part in row) for row in logged)

    assert secret_values(kl_values), "no credential setting found in .env to scan for"
    assert not JWT_SHAPE.search(text), "a bearer token (JWT shape) is in kl.query_log"
    assert "bearer " not in text.lower(), "an Authorization header value is in kl.query_log"
    leaked = leaked_names(text, kl_values)
    assert not leaked, f"the value of {', '.join(leaked)} is in kl.query_log"


def test_the_raw_question_text_is_not_logged_only_its_digest(gateway: Any, owner_conn: Any) -> None:
    marker = f"gate8-raw-question-{uuid.uuid4().hex}"
    gateway.ask(BUYER, f"Which documents mention {marker}?")

    hits = rows(
        owner_conn,
        "SELECT count(*) FROM kl.query_log WHERE detail::text LIKE %s",
        (f"%{marker}%",),
    )
    assert int(hits[0][0]) == 0, "the question text itself was written to kl.query_log"


def test_no_token_or_password_is_in_the_bench_report(kl_values: dict[str, str]) -> None:
    text = evidence_text()
    assert text, "no bench report to scan: run make bench first"
    assert not JWT_SHAPE.search(text), "a bearer token (JWT shape) is in the bench report"
    leaked = leaked_names(text, kl_values)
    assert not leaked, f"the value of {', '.join(leaked)} is in the bench report"
