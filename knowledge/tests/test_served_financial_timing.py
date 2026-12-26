"""Real, signed streamable-HTTP MCP diagnostic on synthetic SQL records. Not a field SLO."""

from __future__ import annotations

import json
import math
import os
import random
import time
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

import kl_mcp_support as support
import pytest
from test_kl_cache_postgres import MIGRATION, _section
from test_kl_cache_postgres import connect as connect
from test_kl_cache_postgres import reader_settings as reader_settings

from ct_dataplane.db import connect_app
from ct_knowledge.audit import PgAuditSink
from ct_knowledge.auth import load_users
from ct_knowledge.backend import DbAnswerCache, open_backend
from ct_knowledge.mcp_server import KnowledgeService, build_app
from ct_knowledge.read_pool import make_reader_pool

pytestmark = pytest.mark.skipif(
    os.getenv("CT_KL_CACHE_NATIVE") != "1" or os.getenv("CT_KL_HTTP_DIAGNOSTIC") != "1",
    reason="requires opt-in, self-owned PostgreSQL cluster and quiet HTTP measurement host",
)
N = 48
SEED = 57121


def populate(connect: Callable[..., Any]) -> str:
    schema = MIGRATION.read_text()
    with connect() as db:
        pg = db.execute("SHOW server_version").fetchone()[0]
        db.execute("CREATE SCHEMA ont")
        db.execute(
            "CREATE TABLE ont.supplier (id text PRIMARY KEY, name text, vendor_code text, "
            "blocked_for_invoices boolean, rating numeric)"
        )
        db.execute(
            "CREATE TABLE ont.invoice (id text PRIMARY KEY, supplier_invoice_no text, "
            "amount_eur numeric, outstanding_eur numeric, status text, on_hold boolean, "
            "hold_comment text, due_date date, posted_at timestamp, supplier_id text)"
        )
        for i in range(N):
            key, code = f"sup.fixture.vendorID_{i:03}", f"vendorID_{i:03}"
            db.execute(
                "INSERT INTO ont.supplier VALUES (%s,%s,%s,false,4)",
                (key, f"Synthetic Supplier {i:03}", code),
            )
            for j in range(3):
                db.execute(
                    "INSERT INTO ont.invoice VALUES "
                    "(%s,%s,11.00,%s,'SUBMITTED',false,NULL,NULL,NULL,%s)",
                    (f"inv.fixture.{i}-{j}", f"S{i}-{j}", 0 if j == 2 else 7, key),
                )
        for view in ("v_supplier", "v_invoice"):
            db.execute(_section(schema, f"CREATE OR REPLACE VIEW kl.{view} ", ";"))
        db.execute(_section(schema, "CREATE TABLE IF NOT EXISTS kl.query_log (", "\n);"))
        for grant in (
            "GRANT USAGE ON SCHEMA ont TO ct_kl_reader",
            "GRANT SELECT ON ont.supplier, ont.invoice, kl.v_supplier, kl.v_invoice "
            "TO ct_kl_reader",
            "GRANT INSERT ON kl.query_log TO ct_kl_reader",
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA kl TO ct_kl_reader",
        ):
            db.execute(grant)
        return str(pg)


@pytest.mark.anyio
async def test_two_served_routes(
    connect: Callable[..., Any], reader_settings: dict[str, str]
) -> None:
    mode = os.environ.get("CT_KL_HTTP_ARM", "direct")
    assert mode in {"direct", "pooled"}
    pg = populate(connect)
    pool = make_reader_pool(reader_settings) if mode == "pooled" else None
    with pool if pool is not None else nullcontext():
        reader = pool.connection if pool is not None else lambda: connect_app(reader_settings)
        service = KnowledgeService(
            open_backend(reader_settings, connect=reader), cache=DbAnswerCache(reader)
        )
        app = build_app(
            service,
            issuer=support.ISSUER,
            jwks=support.jwks_cache(),
            users=load_users(),
            sink=PgAuditSink(lambda: connect_app(reader_settings)),
        )
        observed: dict[str, list[int]] = {
            "lookup_cold": [],
            "sql_cold": [],
            "lookup_repeat": [],
            "sql_repeat": [],
        }
        order = [(i, route) for i in range(N) for route in ("lookup", "sql")]
        random.Random(SEED).shuffle(order)
        with support.live_server(app) as url:
            async with support.mcp_session(
                url, support.token_for("ct-buyer", ("buyer",))
            ) as client:
                for turn in ("cold", "repeat"):
                    for i, route in order:
                        code = f"vendorID_{i:03}"
                        q = (
                            f"Look up supplier sup.fixture.{code}"
                            if route == "lookup"
                            else f"How many open invoices for {code}?"
                        )
                        start = time.perf_counter_ns()
                        result = await client.call_tool("ask", {"question": q})
                        duration = time.perf_counter_ns() - start
                        assert not result.is_error
                        actual = json.loads(support.result_text(result))
                        assert actual["route"] == route
                        assert actual["cached"] == ("none" if turn == "cold" else "exact")
                        if route == "sql":
                            assert (
                                actual["value"] == "2"
                                and actual["citations"][0]["unit"] == "records"
                            )
                        else:
                            assert (
                                actual["citations"][0]["found"]
                                and f"Synthetic Supplier {i:03}" in actual["text"]
                            )
                        observed[f"{route}_{turn}"].append(duration)
    with connect() as db:
        assert dict(
            db.execute(
                "SELECT outcome,count(*) FROM kl.query_log WHERE tool='ask' GROUP BY outcome"
            )
        ) == {"ok": 2 * N, "cached": 2 * N}
    assert all(len(xs) == N and all(x > 0 for x in xs) for xs in observed.values())
    print(
        json.dumps(
            {
                "diagnostic": "served-financial-v1",
                "mode": mode,
                "pg": pg,
                "n_each": N,
                "seed": SEED,
                "unit": "ns",
                "samples": observed,
                "p95_ms": {
                    k: sorted(v)[math.ceil(0.95 * N) - 1] / 1e6 for k, v in observed.items()
                },
            },
            sort_keys=True,
        )
    )
