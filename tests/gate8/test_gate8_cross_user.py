"""G8.3: cross-user reads fail (PHASE_8_PLAN section 2, D7 attempts a to h).

Two real Keycloak users: ct-buyer (group:procurement) must not read a group:legal document, and
ct-analyst (group:legal) is the positive control that must read it. Every denial is also checked
against its positive control, so an empty result for everyone cannot pass.

Attempts (a), (b), (c), (d), (e) and (g) run live below ((d) is in test_gate8_mcp_auth.py). (f)
revoke and (h) purge change the shared corpus, so they are skipped with the reason; their logic is
checked offline in knowledge/tests/test_kl_pipeline.py.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from ct_dataplane.db import connect_app
from ct_knowledge.auth import load_users
from ct_knowledge.bench.common import scope_for
from ct_knowledge.bench.latency import tool_payload
from ct_knowledge.db import scoped
from gate8.support import one, passage_hashes, rows

BUYER = "ct-buyer"
ANALYST = "ct-analyst"
LEGAL_GROUP = "group:legal"


def _legal_only_chunk(owner_conn: Any) -> tuple[str, str]:
    """A chunk whose only principal is group:legal: its document is readable by the analyst
    alone."""
    found = rows(
        owner_conn,
        "SELECT c.content_hash, c.text FROM kl.chunk AS c "
        "WHERE c.principals = ARRAY[%s]::text[] ORDER BY c.chunk_id LIMIT 1",
        (LEGAL_GROUP,),
    )
    assert found, "the corpus has no legal-only chunk to test with (positive control missing)"
    return str(found[0][0]), str(found[0][1])


def test_a_buyer_does_not_find_a_legal_only_document_and_the_analyst_does(
    gateway: Any, owner_conn: Any
) -> None:
    content_hash, text = _legal_only_chunk(owner_conn)
    query = " ".join(text.split()[:12])

    buyer = gateway.payload(BUYER, "search_documents", {"query": query, "k": 10})
    analyst = gateway.payload(ANALYST, "search_documents", {"query": query, "k": 10})

    assert content_hash not in passage_hashes(buyer), "a buyer read a legal-only document"
    assert content_hash in passage_hashes(analyst), "positive control: the analyst must see it"


def test_a_buyer_gets_the_same_not_found_for_a_legal_document_id_as_for_a_missing_one(
    gateway: Any, owner_conn: Any
) -> None:
    content_hash, _ = _legal_only_chunk(owner_conn)

    hidden = gateway.payload(BUYER, "get_object", {"kind": "document", "key": content_hash})
    missing = gateway.payload(BUYER, "get_object", {"kind": "document", "key": "0" * 64})
    visible = gateway.payload(ANALYST, "get_object", {"kind": "document", "key": content_hash})

    assert hidden.get("found") is False, "a buyer got a legal document by id"
    assert missing.get("found") is False
    assert hidden.get("fields") == missing.get("fields") == {}, "hidden and missing must read alike"
    assert visible.get("found") is True, "positive control: the analyst must find it by id"


def test_the_reader_role_selects_no_legal_only_chunk_for_a_buyer(kl_values: dict[str, str]) -> None:
    """A legal-only chunk is one whose only principal is group:legal. A chunk that is also shared
    with procurement is legitimately visible to a buyer, so the check is on legal-only chunks and
    on chunks with no overlap with the buyer's principals, not on any chunk that names legal."""
    buyer_scope = scope_for(BUYER, load_users())
    analyst_scope = scope_for(ANALYST, load_users())
    buyer_principals = sorted(buyer_scope.principals)
    with connect_app(kl_values) as conn:
        with scoped(conn, buyer_scope) as cur:
            cur.execute(
                "SELECT count(*) FROM kl.chunk WHERE principals = ARRAY[%s]::text[]",
                (LEGAL_GROUP,),
            )
            buyer_legal_only = int(cur.fetchone()[0])
            cur.execute(
                "SELECT count(*) FROM kl.chunk WHERE NOT (principals && %s::text[])",
                (buyer_principals,),
            )
            buyer_without_overlap = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM kl.chunk")
            buyer_all = int(cur.fetchone()[0])
        with scoped(conn, analyst_scope) as cur:
            cur.execute(
                "SELECT count(*) FROM kl.chunk WHERE principals = ARRAY[%s]::text[]",
                (LEGAL_GROUP,),
            )
            analyst_legal_only = int(cur.fetchone()[0])

    assert buyer_legal_only == 0, "the buyer's reader scope selected legal-only chunks"
    assert buyer_without_overlap == 0, "the buyer's reader scope selected chunks it may not read"
    assert buyer_all > 0, "positive control: the buyer scope must still read its own chunks"
    assert analyst_legal_only > 0, "positive control: the analyst scope must read the legal chunks"


def test_the_reader_role_with_no_principals_selects_nothing(kl_values: dict[str, str]) -> None:
    with connect_app(kl_values) as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE ct_kl_reader")
        cur.execute("SELECT count(*) FROM kl.chunk")
        without_principals = int(cur.fetchone()[0])

    assert without_principals == 0, "a reader with no ct.principals setting saw chunk rows"


def test_a_tool_call_with_an_identity_field_is_refused(gateway: Any) -> None:
    token = gateway.token(BUYER)
    _, refused_body = gateway.call(
        token, "search_documents", {"query": "purchase order approval", "k": 5, "user": "ct-admin"}
    )
    _, allowed_body = gateway.call(
        token, "search_documents", {"query": "purchase order approval", "k": 5}
    )

    assert tool_payload(refused_body) == {}, "a call naming another user was answered"
    assert "passages" in tool_payload(allowed_body), (
        "positive control: the same call without it works"
    )


def test_every_tool_schema_is_closed_to_extra_fields(gateway: Any) -> None:
    token = gateway.token(BUYER)
    _, body = gateway.post(token, {"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
    tools = body["result"]["tools"]

    assert {tool["name"] for tool in tools} == {
        "search_documents",
        "get_object",
        "query_metric",
        "traverse",
        "list_sources",
        "ask",
    }
    open_tools = [
        tool["name"]
        for tool in tools
        if tool["inputSchema"].get("additionalProperties") is not False
    ]
    assert not open_tools, f"tool schemas that accept extra fields: {open_tools}"


def test_a_cached_answer_is_not_served_across_scopes(gateway: Any) -> None:
    question = f"Which documents discuss merger term sheets for review {uuid.uuid4().hex}?"

    first_analyst = gateway.ask(ANALYST, question)
    second_analyst = gateway.ask(ANALYST, question)
    buyer = gateway.ask(BUYER, question)

    assert first_analyst.get("cached") == "none", "the nonce question must be fresh"
    assert second_analyst.get("cached") == "exact", (
        "positive control: the same scope hits its cache"
    )
    assert buyer.get("cached") == "none", "a buyer was served the analyst's cache entry"


def test_every_kl_view_is_security_invoker(owner_conn: Any) -> None:
    views = rows(
        owner_conn,
        "SELECT c.relname FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'kl' AND c.relkind = 'v'",
    )
    unsafe = rows(
        owner_conn,
        "SELECT c.relname FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'kl' AND c.relkind = 'v' "
        "AND NOT (coalesce(c.reloptions, '{}'::text[]) @> ARRAY['security_invoker=true'])",
    )

    assert views, "positive control: the kl views must exist"
    assert not unsafe, f"kl views without security_invoker: {[row[0] for row in unsafe]}"


def test_every_kl_table_with_principals_has_row_level_security(owner_conn: Any) -> None:
    tables = rows(
        owner_conn,
        "SELECT c.relname, c.relrowsecurity FROM pg_class AS c "
        "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "JOIN information_schema.columns AS col "
        "  ON col.table_schema = 'kl' AND col.table_name = c.relname "
        "AND col.column_name = 'principals' "
        "WHERE n.nspname = 'kl' AND c.relkind = 'r'",
    )

    assert tables, "positive control: kl tables with a principals column must exist"
    no_rls = [name for name, enabled in tables if not enabled]
    assert not no_rls, f"kl tables with principals but no RLS: {no_rls}"


def test_the_reader_role_cannot_read_the_principal_map_or_the_raw_acl(owner_conn: Any) -> None:
    grants = {
        target: one(
            owner_conn, "SELECT has_table_privilege('ct_kl_reader', %s, 'SELECT')", (target,)
        )
        for target in ("kl.user_principal", "raw.location_acl")
    }

    assert grants == {"kl.user_principal": False, "raw.location_acl": False}


@pytest.mark.skip(
    reason="revoke changes the shared corpus ACL and needs a rerun of make kl-ingest; the logic is "
    "checked offline in knowledge/tests/test_kl_pipeline.py "
    "(test_plan_revoke_updates_the_location_and_the_chunk_acl)"
)
def test_a_revoked_group_loses_its_chunks_and_its_cache_rows() -> None:  # pragma: no cover
    raise AssertionError("not run live")


@pytest.mark.skip(
    reason="deleting a source location changes the shared corpus; the purge logic is checked "
    "offline in knowledge/tests/test_kl_pipeline.py "
    "(test_plan_purges_a_removed_location_and_then_its_orphan_document)"
)
def test_a_deleted_location_purges_its_links_and_orphan_chunks() -> None:  # pragma: no cover
    raise AssertionError("not run live")
