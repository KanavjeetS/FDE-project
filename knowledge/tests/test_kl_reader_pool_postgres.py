"""Native pool isolation, backpressure and cleanup on the disposable cache cluster only."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from psycopg_pool import PoolClosed, PoolTimeout, TooManyRequests
from test_kl_cache_postgres import A, B
from test_kl_cache_postgres import connect as connect
from test_kl_cache_postgres import reader_settings as reader_settings

from ct_knowledge import cache
from ct_knowledge.db import scoped
from ct_knowledge.read_pool import make_reader_pool

pytestmark = pytest.mark.skipif(
    os.getenv("CT_KL_CACHE_NATIVE") != "1", reason="opt-in isolated native PostgreSQL pool proof"
)


def test_one_connection_never_retains_prior_scope_or_session_state(
    reader_settings: dict[str, str],
) -> None:
    pool = make_reader_pool(reader_settings)
    assert pool is not None
    with pool:
        with pool.connection() as conn:
            pid = conn.info.backend_pid
            assert conn.execute("SELECT current_user, session_user").fetchone() == (
                "ct_kl_reader",
                "fixture_reader",
            )
            with scoped(conn, A, vector_search=False) as cur:
                generation, _ = cache.get_current(cur, A, "pool evidence")
                cache.put(cur, A, "pool evidence", generation, {"text": "alice's synthetic order"})
            # Even accidentally session-level state in one client must be scrubbed on return.
            conn.execute("SELECT set_config('ct.principals', 'user:alice', false)")
            conn.execute("CREATE TEMP TABLE fixture_leftover (i integer)")
        with pool.connection() as same:
            assert same.info.backend_pid == pid  # not accidentally testing two distinct sessions
            assert same.execute(
                "SELECT current_user, NULLIF(current_setting('ct.principals', true), ''), "
                "to_regclass('pg_temp.fixture_leftover')"
            ).fetchone() == ("ct_kl_reader", None, None)
            with scoped(same, B, vector_search=False) as cur:
                cur.execute("SELECT count(*) FROM kl.answer_cache")  # RLS, no app filter
                assert cur.fetchone() == (0,)
                assert cache.get_current(cur, B, "pool evidence")[1] is None
            with scoped(same, A, vector_search=False) as cur:
                assert cache.get_current(cur, A, "pool evidence")[1] == {
                    "text": "alice's synthetic order"
                }


@pytest.mark.parametrize("exception", [ValueError, asyncio.CancelledError])
def test_transaction_exception_and_cancellation_roll_back(
    reader_settings: dict[str, str],
    exception: type[BaseException],
) -> None:
    pool = make_reader_pool(reader_settings)
    assert pool is not None
    q = f"rollback-{exception.__name__}"
    with pool:
        with (
            pytest.raises(exception),
            pool.connection() as conn,
            scoped(conn, A, vector_search=False) as cur,
        ):
            pid = conn.info.backend_pid
            version, _ = cache.get_current(cur, A, q)
            cache.put(cur, A, q, version, {"text": "must not commit"})
            raise exception()
        with pool.connection() as conn:
            assert conn.info.backend_pid == pid
            with scoped(conn, A, vector_search=False) as cur:
                assert cache.get_current(cur, A, q)[1] is None
            with scoped(conn, B, vector_search=False) as cur:
                assert cache.get_current(cur, B, q)[1] is None


def test_waiting_clients_are_bounded_and_shutdown_returns_no_session(
    reader_settings: dict[str, str],
    connect: Callable[..., Any],
) -> None:
    pool = make_reader_pool(reader_settings)
    assert pool is not None

    def wait() -> None:
        with pytest.raises(PoolTimeout), pool.connection():
            pytest.fail("borrowed the one held connection")

    with pool, ThreadPoolExecutor(max_workers=2) as workers:
        with pool.connection() as held:
            pid = held.info.backend_pid
            waiting = [workers.submit(wait) for _ in range(2)]
            until = time.monotonic() + 0.8
            while pool.get_stats().get("requests_waiting", 0) < 2:
                if time.monotonic() > until:
                    pytest.fail("waiters never reached the queue")
                time.sleep(0.005)
            with pytest.raises(TooManyRequests), pool.connection():
                pytest.fail("unbounded waiting queue")
            for future in waiting:
                future.result(timeout=2)
        with pool.connection() as conn:
            assert conn.info.backend_pid == pid
    with pytest.raises(PoolClosed), pool.connection():
        pytest.fail("shutdown pool accepted a request")
    with connect() as owner:
        owner.autocommit = True
        until = time.monotonic() + 2
        while owner.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE pid = %s", (pid,)
        ).fetchone() != (0,):
            if time.monotonic() > until:
                pytest.fail("closed pool left its backend session alive")
            time.sleep(0.01)


def test_a_broken_connection_is_not_returned_to_the_next_caller(
    reader_settings: dict[str, str],
) -> None:
    pool = make_reader_pool(reader_settings)
    assert pool is not None
    with pool:
        with pytest.raises(RuntimeError, match="did not return idle"), pool.connection() as broken:
            old_pid = broken.info.backend_pid
            broken.close()  # simulate a disconnected session from this disposable fixture only
        with pool.connection() as fresh:
            assert fresh.info.backend_pid != old_pid
            assert fresh.execute(
                "SELECT current_user, NULLIF(current_setting('ct.principals',true),'')"
            ).fetchone() == ("ct_kl_reader", None)


@pytest.mark.anyio
async def test_signed_http_ask_uses_real_cache_role_view_and_audit(
    reader_settings: dict[str, str],
    connect: Callable[..., Any],
) -> None:
    import json

    import kl_mcp_support as support
    from test_kl_cache_postgres import MIGRATION, _section

    from ct_dataplane.db import connect_app
    from ct_knowledge.audit import PgAuditSink
    from ct_knowledge.auth import load_users
    from ct_knowledge.backend import DbAnswerCache, open_backend
    from ct_knowledge.mcp_server import KnowledgeService, build_app

    schema = MIGRATION.read_text(encoding="utf-8")
    key = "sup.fixture.K001"
    q = f"Look up supplier {key}"
    with connect() as owner:
        # Exactly one fictional row. Its five columns are sufficient for the unmodified role view;
        # this deliberately omits the unrelated ontology and never needs an external dataset.
        owner.execute("CREATE SCHEMA ont")
        owner.execute(
            "CREATE TABLE ont.supplier (id text PRIMARY KEY, name text, vendor_code text, "
            "blocked_for_invoices boolean, rating numeric)"
        )
        owner.execute(
            "INSERT INTO ont.supplier VALUES (%s, %s, 'K001', false, 4)", (key, "Synthetic Atlas")
        )
        owner.execute(_section(schema, "CREATE OR REPLACE VIEW kl.v_supplier ", ";"))
        owner.execute(_section(schema, "CREATE TABLE IF NOT EXISTS kl.query_log (", "\n);"))
        for grant in (
            "GRANT USAGE ON SCHEMA ont TO ct_kl_reader",
            "GRANT SELECT ON ont.supplier, kl.v_supplier TO ct_kl_reader",
            "GRANT INSERT ON kl.query_log TO ct_kl_reader",
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA kl TO ct_kl_reader",
        ):
            owner.execute(grant)
    pool = make_reader_pool(reader_settings)
    assert pool is not None
    with pool:
        service = KnowledgeService(
            open_backend(reader_settings, connect=pool.connection),
            cache=DbAnswerCache(pool.connection),
        )
        app = build_app(
            service,
            issuer=support.ISSUER,
            jwks=support.jwks_cache(),
            users=load_users(),
            sink=PgAuditSink(lambda: connect_app(reader_settings)),
        )
        with support.live_server(app) as url:
            outcomes = []
            for username, roles in (
                ("ct-buyer", ("buyer",)),
                ("ct-nobody", ()),
                ("ct-buyer", ("buyer",)),
            ):
                async with support.mcp_session(url, support.token_for(username, roles)) as client:
                    result = await client.call_tool("ask", {"question": q})
                    assert not result.is_error, support.result_text(result)
                    outcomes.append(json.loads(support.result_text(result)))
        assert [a["cached"] for a in outcomes] == ["none", "none", "exact"]
        assert "Synthetic Atlas" in outcomes[0]["text"] == outcomes[2]["text"]
        assert "Synthetic Atlas" not in outcomes[1]["text"]
        assert [a["citations"][0]["found"] for a in outcomes] == [True, False, True]
    with connect() as owner:
        rows = owner.execute(
            "SELECT username, outcome FROM kl.query_log WHERE tool = 'ask' ORDER BY query_id"
        ).fetchall()
        assert rows == [("ct-buyer", "ok"), ("ct-nobody", "ok"), ("ct-buyer", "cached")]
