"""Task 8.8: the MCP server end to end (PHASE_8_PLAN D6, D7, D8, D9, D11, section 5).

A real streamable-HTTP server on 127.0.0.1 in this process, a real MCP client, a bearer token
signed by a local key, and the fake backend (task 8.7 stands in). This is the in-process client
round trip the task asks for.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx2
import kl_mcp_support as support
import mcp
import pytest
from kl_mcp_support import FakeAnswerCache, FakeBackend, live_server, mcp_session, result_text

from ct_knowledge.audit import MemoryAuditSink
from ct_knowledge.auth import AUDIENCE, load_users
from ct_knowledge.mcp_server import TOOL_ARGUMENTS, KnowledgeService, build_app

EXPECTED_TOOLS = {
    "search_documents",
    "get_object",
    "query_metric",
    "traverse",
    "list_sources",
    "ask",
}
FORBIDDEN_PROPERTIES = {"user", "username", "principals", "principal", "role", "roles", "token"}


@pytest.fixture(scope="module")
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture(scope="module")
def cache() -> FakeAnswerCache:
    return FakeAnswerCache()


@pytest.fixture(scope="module")
def sink() -> MemoryAuditSink:
    return MemoryAuditSink()


@pytest.fixture(scope="module")
def base_url(backend: FakeBackend, cache: FakeAnswerCache, sink: MemoryAuditSink) -> Iterator[str]:
    service = KnowledgeService(backend, cache=cache)
    app = build_app(
        service,
        issuer=support.ISSUER,
        jwks=support.jwks_cache(),
        users=load_users(),
        sink=sink,
    )
    with live_server(app) as url:
        yield url


def buyer() -> str:
    return support.token_for("ct-buyer", ("buyer",))


def analyst() -> str:
    return support.token_for("ct-analyst", ("analyst",))


def nobody() -> str:
    return support.token_for("ct-nobody", ())


def payload(result: Any) -> dict[str, Any]:
    assert not result.is_error, result_text(result)
    return json.loads(result_text(result))


@pytest.mark.anyio
async def test_the_server_exposes_exactly_the_six_planned_tools(base_url: str) -> None:
    async with mcp_session(base_url, buyer()) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
    assert set(TOOL_ARGUMENTS) == EXPECTED_TOOLS


@pytest.mark.anyio
async def test_every_input_schema_is_closed_and_names_no_identity(base_url: str) -> None:
    async with mcp_session(base_url, buyer()) as client:
        tools = (await client.list_tools()).tools
    for tool in tools:
        schema = tool.input_schema
        assert schema.get("additionalProperties") is False, tool.name
        assert not FORBIDDEN_PROPERTIES & set(schema.get("properties", {})), tool.name


@pytest.mark.anyio
async def test_search_returns_only_what_the_callers_groups_may_read(base_url: str) -> None:
    async with mcp_session(base_url, buyer()) as client:
        mine = payload(
            await client.call_tool("search_documents", {"query": "procurement playbook"})
        )
        hidden = payload(await client.call_tool("search_documents", {"query": "merger term sheet"}))
    assert [p["source_uri"] for p in mine["passages"]] == ["enterprise/s3/procurement/playbook.md"]
    assert hidden == {"passages": []}


@pytest.mark.anyio
async def test_a_group_member_sees_the_document_a_buyer_cannot(base_url: str) -> None:
    async with mcp_session(base_url, analyst()) as client:
        seen = payload(await client.call_tool("search_documents", {"query": "merger term sheet"}))
    assert [p["source_uri"] for p in seen["passages"]] == ["enterprise/sharepoint/legal/nda.md"]


@pytest.mark.anyio
async def test_a_user_with_no_groups_and_no_role_gets_the_same_empty_reply(base_url: str) -> None:
    async with mcp_session(base_url, nobody()) as client:
        empty = await client.call_tool("search_documents", {"query": "merger term sheet"})
    async with mcp_session(base_url, buyer()) as client:
        also_empty = await client.call_tool("search_documents", {"query": "merger term sheet"})
    assert result_text(empty) == result_text(also_empty)


@pytest.mark.anyio
async def test_get_object_reads_as_not_found_for_a_caller_outside_the_ontology_roles(
    base_url: str,
) -> None:
    key = support.SUPPLIER_KEY
    async with mcp_session(base_url, nobody()) as client:
        hidden = payload(await client.call_tool("get_object", {"kind": "supplier", "key": key}))
    async with mcp_session(base_url, analyst()) as client:
        visible = payload(await client.call_tool("get_object", {"kind": "supplier", "key": key}))
    assert hidden["found"] is False
    assert hidden["fields"] == {}
    assert visible["found"] is True
    assert visible["fields"]["name"] == "Acme Parts"


@pytest.mark.anyio
async def test_query_metric_returns_rows_and_value_for_an_ontology_role(base_url: str) -> None:
    async with mcp_session(base_url, analyst()) as client:
        result = payload(await client.call_tool("query_metric", {"name": "invoices_on_hold"}))
    assert result["name"] == "invoices_on_hold"
    assert result["view"] == "kl.v_metric_invoices_on_hold"
    assert result["value"] == "1200.50"
    assert result["rows"][0]["invoice_count"] == 2


@pytest.mark.anyio
async def test_query_metric_gives_an_exact_zero_when_the_scope_sees_no_rows(base_url: str) -> None:
    async with mcp_session(base_url, nobody()) as client:
        result = payload(await client.call_tool("query_metric", {"name": "invoices_on_hold"}))
    assert result["rows"] == []
    assert result["value"] == "0.00"


@pytest.mark.anyio
async def test_bad_tool_input_is_a_tool_error_not_a_crash(base_url: str) -> None:
    async with mcp_session(base_url, buyer()) as client:
        unknown_metric = await client.call_tool("query_metric", {"name": "drop_tables"})
        too_deep = await client.call_tool(
            "traverse", {"kind": "supplier", "key": support.SUPPLIER_KEY, "depth": 3}
        )
        bad_kind = await client.call_tool("get_object", {"kind": "table", "key": "x"})
        empty_query = await client.call_tool("search_documents", {"query": "   "})
    assert unknown_metric.is_error
    assert too_deep.is_error
    assert bad_kind.is_error
    assert empty_query.is_error


@pytest.mark.anyio
async def test_traverse_and_list_sources_are_scoped(base_url: str) -> None:
    async with mcp_session(base_url, analyst()) as client:
        graph = payload(
            await client.call_tool(
                "traverse", {"kind": "supplier", "key": support.SUPPLIER_KEY, "depth": 2}
            )
        )
        sources = payload(await client.call_tool("list_sources", {}))
    assert graph["neighbours"] == [{"type": "invoice", "key": "INV-1001"}]
    systems = {row["source_system"] for row in sources["sources"]}
    # The analyst's only group is legal, and the only legal document is in SharePoint.
    assert systems == {"sharepoint"}


@pytest.mark.anyio
async def test_ask_answers_a_structured_question_from_the_metric(base_url: str) -> None:
    async with mcp_session(base_url, analyst()) as client:
        answer = payload(
            await client.call_tool("ask", {"question": "total value of invoices on hold"})
        )
    assert answer["route"] == "sql"
    assert answer["value"] == "1200.50"
    assert {
        "type": "metric",
        "metric": "invoices_on_hold",
        "view": "kl.v_metric_invoices_on_hold",
    } in answer["citations"]
    assert answer["cached"] == "none"


@pytest.mark.anyio
async def test_ask_cache_is_per_scope_and_a_repeat_by_the_same_scope_is_cached(
    base_url: str, sink: MemoryAuditSink
) -> None:
    question = "What is the total value of invoices on hold today?"
    async with mcp_session(base_url, analyst()) as client:
        first = payload(await client.call_tool("ask", {"question": question}))
        second = payload(await client.call_tool("ask", {"question": question}))
    async with mcp_session(base_url, buyer()) as client:
        other = payload(await client.call_tool("ask", {"question": question}))
    assert first["cached"] == "none"
    assert second["cached"] == "exact"
    assert other["cached"] == "none"
    outcomes = [
        row.outcome for row in sink.rows if row.tool == "ask" and row.username == "ct-analyst"
    ]
    assert outcomes[-1] == "cached"


@pytest.mark.anyio
async def test_ask_with_no_visible_evidence_gives_the_neutral_reply(base_url: str) -> None:
    async with mcp_session(base_url, nobody()) as client:
        answer = payload(await client.call_tool("ask", {"question": "merger term sheet"}))
    assert answer["text"] == "No matching passages or records were found in your scope."
    assert answer["citations"] == []


@pytest.mark.anyio
async def test_every_call_is_audited_with_the_verified_username_and_no_raw_question(
    base_url: str, sink: MemoryAuditSink
) -> None:
    question = "merger term sheet"
    async with mcp_session(base_url, buyer()) as client:
        await client.call_tool("search_documents", {"query": question})
    rows = [
        row for row in sink.rows if row.tool == "search_documents" and row.username == "ct-buyer"
    ]
    assert rows
    assert rows[-1].outcome == "ok"
    assert rows[-1].detail["query_len"] == len(question)
    assert question not in json.dumps([row.detail for row in sink.rows])


@pytest.mark.anyio
async def test_an_identity_argument_over_the_wire_never_reaches_the_backend(
    base_url: str, backend: FakeBackend
) -> None:
    before = len(backend.calls)
    async with mcp_session(base_url, buyer()) as client:
        with pytest.raises(mcp.MCPError):
            await client.call_tool("search_documents", {"query": "merger", "user": "ct-admin"})
    assert len(backend.calls) == before


@pytest.mark.anyio
async def test_a_request_without_a_token_is_refused_at_http_level(base_url: str) -> None:
    async with httpx2.AsyncClient() as http:
        response = await http.post(
            f"{base_url}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
        )
    assert response.status_code == 401


@pytest.mark.anyio
async def test_a_token_issued_for_another_client_is_refused_at_http_level(base_url: str) -> None:
    token = support.sign(aud="account", azp="another-client")
    async with httpx2.AsyncClient() as http:
        response = await http.post(
            f"{base_url}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )
    assert response.status_code == 401
    assert AUDIENCE == "ct-kl"


@pytest.mark.anyio
async def test_no_audit_row_or_reply_carries_a_token(base_url: str, sink: MemoryAuditSink) -> None:
    token = buyer()
    async with mcp_session(base_url, token) as client:
        result = await client.call_tool("list_sources", {})
    assert not result.is_error
    dumped = json.dumps([(row.username, row.tool, row.detail) for row in sink.rows])
    assert token not in dumped
    assert token not in result_text(result)
