"""Task 8.8: the HTTP gate in front of the MCP app (PHASE_8_PLAN D6, D7 a-d, gate G8.6).

Driven as a raw ASGI app with a recording inner app, so each denial and each audit row is checked
without a server. The live round trip is in test_kl_mcp_tools.py.
"""

from __future__ import annotations

import json
from typing import Any

import kl_mcp_support as support
import pytest

from ct_knowledge import timing
from ct_knowledge.audit import MemoryAuditSink
from ct_knowledge.auth import JwksCache, load_users
from ct_knowledge.mcp_server import MCP_PATH, KlGate, current_identity

MAX_BODY = 4096


class RecordingApp:
    """Stands in for the MCP app: records the identity it was called under and the body it got."""

    def __init__(self, status: int = 200, raise_exc: Exception | None = None) -> None:
        self.status = status
        self.raise_exc = raise_exc
        self.seen: list[dict[str, Any]] = []

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        message = await receive()
        identity = current_identity()
        self.seen.append(
            {
                "body": message.get("body", b""),
                "username": identity.username if identity else None,
                "principals": sorted(identity.scope.principals) if identity else [],
            }
        )
        if self.raise_exc is not None:
            raise self.raise_exc
        await send(
            {
                "type": "http.response.start",
                "status": self.status,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"ok": true}'})


async def call(
    app: Any,
    *,
    method: str = "POST",
    path: str = MCP_PATH,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    sent: list[dict[str, Any]] = []
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "query_string": b"",
        "root_path": "",
        "scheme": "http",
        "server": ("127.0.0.1", 8765),
        "client": ("127.0.0.1", 50000),
        "http_version": "1.1",
    }
    await app(scope, receive, send)
    status = int(sent[0]["status"])
    response_headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in sent[0].get("headers", [])
    }
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, response_headers, payload


def gate(inner: Any, sink: MemoryAuditSink, *, max_body: int = MAX_BODY) -> KlGate:
    return KlGate(
        inner,
        issuer=support.ISSUER,
        jwks=support.jwks_cache(),
        users=load_users(),
        sink=sink,
        max_body=max_body,
    )


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


RPC_CALL = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "search_documents", "arguments": {"query": "hold"}},
    }
).encode()
RPC_INIT = json.dumps(
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
).encode()
RPC_CALL_WITH_USER = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 8,
        "method": "tools/call",
        "params": {
            "name": "search_documents",
            "arguments": {"query": "hold", "user": "ct-admin", "principals": ["role:admin"]},
        },
    }
).encode()


@pytest.mark.anyio
async def test_missing_authorization_is_401_no_token_and_audited() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, headers, body = await call(gate(inner, sink), body=RPC_CALL)
    assert status == 401
    assert headers["www-authenticate"].startswith("Bearer")
    assert json.loads(body)["error"] == "invalid_token"
    assert inner.seen == []
    assert [row.outcome for row in sink.rows] == ["denied"]
    assert sink.rows[0].username is None
    assert sink.rows[0].detail["reason"] == "no_token"


@pytest.mark.anyio
async def test_a_non_bearer_scheme_is_401_invalid_token() -> None:
    sink = MemoryAuditSink()
    status, _, _ = await call(
        gate(RecordingApp(), sink), headers={"authorization": "Basic dXNlcjpwYXNz"}, body=RPC_CALL
    )
    assert status == 401
    assert sink.rows[0].detail["reason"] == "invalid_token"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("label", "token"),
    [
        ("bad signature", support.foreign_key_token()),
        ("expired", support.sign(lifetime=-120)),
        ("wrong audience", support.sign(aud="account", azp="another-client")),
        ("hs256 algorithm", support.sign(algorithm="HS256")),
        ("unknown key id", support.sign(kid="rotated-away")),
        ("wrong issuer", support.sign(iss="http://evil.example/realms/x")),
        ("malformed", "not.a.jwt"),
    ],
)
async def test_every_rejected_token_is_401_and_audited_without_identity(
    label: str, token: str
) -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, _, body = await call(gate(inner, sink), headers=bearer(token), body=RPC_CALL)
    assert status == 401, label
    assert inner.seen == [], label
    assert sink.rows[0].outcome == "denied"
    assert sink.rows[0].username is None
    assert sink.rows[0].detail["reason"] == "invalid_token"
    assert token not in json.dumps([row.detail for row in sink.rows])
    assert token.encode() not in body


@pytest.mark.anyio
async def test_a_valid_token_reaches_the_app_with_the_token_identity_and_is_audited() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, _, _ = await call(
        gate(inner, sink),
        headers=bearer(support.token_for("ct-analyst", ("analyst",))),
        body=RPC_INIT,
    )
    assert status == 200
    assert inner.seen[0]["username"] == "ct-analyst"
    assert "group:legal" in inner.seen[0]["principals"]
    assert "role:analyst" in inner.seen[0]["principals"]
    assert "user:ct-analyst" in inner.seen[0]["principals"]
    row = sink.rows[0]
    assert (row.username, row.outcome, row.tool) == ("ct-analyst", "ok", "initialize")
    assert row.detail["rpc_method"] == "initialize"
    assert row.detail["status"] == 200


@pytest.mark.anyio
async def test_a_tools_call_that_never_reached_a_tool_is_an_error_not_an_ok() -> None:
    sink = MemoryAuditSink()
    await call(
        gate(RecordingApp(), sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=RPC_CALL,
    )
    assert sink.rows[0].outcome == "error"
    assert sink.rows[0].tool == "search_documents"


@pytest.mark.anyio
async def test_a_user_missing_from_the_principal_file_gets_no_groups() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    await call(gate(inner, sink), headers=bearer(support.token_for("ct-stranger")), body=RPC_CALL)
    assert inner.seen[0]["principals"] == ["user:ct-stranger"]


@pytest.mark.anyio
async def test_an_identity_argument_is_refused_before_any_tool_runs() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, _, body = await call(
        gate(inner, sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=RPC_CALL_WITH_USER,
    )
    assert status == 200
    reply = json.loads(body)
    assert reply["id"] == 8
    assert reply["error"]["code"] == -32602
    assert "user" in reply["error"]["message"]
    assert inner.seen == []
    row = sink.rows[0]
    assert row.outcome == "denied"
    assert row.username == "ct-buyer"
    assert row.detail["reason"] == "unknown_argument"
    assert sorted(row.detail["arguments"]) == ["principals", "user"]


@pytest.mark.anyio
async def test_an_oversized_body_is_413_and_audited() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, _, _ = await call(
        gate(inner, sink, max_body=64),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=b"x" * 200,
    )
    assert status == 413
    assert inner.seen == []
    assert sink.rows[0].detail["reason"] == "payload_too_large"


@pytest.mark.anyio
async def test_a_get_without_a_token_is_refused_too() -> None:
    sink = MemoryAuditSink()
    status, _, _ = await call(gate(RecordingApp(), sink), method="GET")
    assert status == 401
    assert sink.rows[0].detail["http_method"] == "GET"


@pytest.mark.anyio
async def test_other_paths_pass_through_untouched_and_unaudited() -> None:
    sink = MemoryAuditSink()
    inner = RecordingApp()
    status, _, _ = await call(gate(inner, sink), path="/health")
    assert status == 200
    assert sink.rows == []
    assert inner.seen[0]["username"] is None


@pytest.mark.anyio
async def test_a_body_that_is_not_json_is_still_audited_as_a_plain_request() -> None:
    sink = MemoryAuditSink()
    await call(
        gate(RecordingApp(), sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=b"{not json",
    )
    assert sink.rows[0].tool == "http_post"
    assert sink.rows[0].outcome == "ok"


@pytest.mark.anyio
async def test_a_500_from_the_app_is_an_error_row_and_a_404_is_an_error_too() -> None:
    sink = MemoryAuditSink()
    await call(
        gate(RecordingApp(status=500), sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=RPC_CALL,
    )
    await call(
        gate(RecordingApp(status=404), sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=RPC_CALL,
    )
    assert [row.outcome for row in sink.rows] == ["error", "error"]


@pytest.mark.anyio
async def test_an_exception_in_the_app_is_audited_as_error_and_re_raised() -> None:
    sink = MemoryAuditSink()
    boom = RuntimeError("database offline")
    with pytest.raises(RuntimeError, match="database offline"):
        await call(
            gate(RecordingApp(raise_exc=boom), sink),
            headers=bearer(support.token_for("ct-buyer", ("buyer",))),
            body=RPC_CALL,
        )
    assert sink.rows[0].outcome == "error"
    assert sink.rows[0].username == "ct-buyer"


@pytest.mark.anyio
async def test_the_bearer_token_never_appears_in_any_audit_row() -> None:
    sink = MemoryAuditSink()
    token = support.token_for("ct-buyer", ("buyer",))
    await call(gate(RecordingApp(), sink), headers=bearer(token), body=RPC_CALL)
    await call(gate(RecordingApp(), sink), headers=bearer(token), body=RPC_CALL_WITH_USER)
    await call(
        gate(RecordingApp(), sink), headers={"authorization": f"Bearer {token}x"}, body=RPC_CALL
    )
    dumped = json.dumps([(row.username, row.tool, row.detail) for row in sink.rows])
    assert token not in dumped
    assert token[:40] not in dumped


@pytest.mark.anyio
async def test_the_jwks_cache_is_used_for_verification() -> None:
    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return support.JWKS_DOCUMENT

    sink = MemoryAuditSink()
    app = KlGate(
        RecordingApp(),
        issuer=support.ISSUER,
        jwks=JwksCache(fetch),
        users=load_users(),
        sink=sink,
    )
    token = support.token_for("ct-buyer", ("buyer",))
    await call(app, headers=bearer(token), body=RPC_CALL)
    await call(app, headers=bearer(token), body=RPC_CALL)
    assert len(calls) == 1


@pytest.mark.anyio
async def test_a_reply_carries_the_token_check_time_in_its_server_timing_header() -> None:
    """G8.4: the token check is timed by the gate and sent as a Server-Timing entry, so the bench
    can split it out of the client total."""
    sink = MemoryAuditSink()
    status, headers, _ = await call(
        gate(RecordingApp(), sink),
        headers=bearer(support.token_for("ct-buyer", ("buyer",))),
        body=RPC_CALL,
    )

    assert status == 200
    timings = timing.parse_server_timing(headers.get("server-timing"))
    assert set(timings) == {"token_check"}
    assert timings["token_check"] >= 0.0
