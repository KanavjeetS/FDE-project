"""Bounded real signed multi-persona MCP HTTP, including negative and audit controls."""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

import anyio
import httpx2
import kl_mcp_support as support
import pytest
from multipersona_trace import TimedAudit, cpu_stat, wait_samples
from test_kl_cache_postgres import connect as connect
from test_kl_cache_postgres import reader_settings as reader_settings
from test_served_financial_timing import populate

from ct_dataplane.db import connect_app
from ct_knowledge.audit import PgAuditSink
from ct_knowledge.auth import load_users
from ct_knowledge.backend import DbAnswerCache, open_backend
from ct_knowledge.mcp_server import KnowledgeService, build_app
from ct_knowledge.read_pool import make_reader_pool

PERSONAS = {
    "ct-buyer": ("buyer",),
    "ct-ap-manager": ("ap_manager",),
    "ct-ap-manager-2": ("ap_manager",),
    "ct-nobody": (),
}
ARMS = {"sequential": [0, 1, 2, 3, 4, 5, 6, 999], "concurrent": [8, 9, 10, 11, 12, 13, 14, 998]}
SEED = 92641


def question(i: int, route: str) -> str:
    code = f"vendorID_{i:03}"
    if route == "lookup":
        return f"Look up supplier sup.fixture.{code}"
    return f"How many open invoices for {code}?"


def expected_scope_hash(user: str) -> str:
    groups = {
        "ct-buyer": ("procurement",),
        "ct-ap-manager": ("finance",),
        "ct-ap-manager-2": ("finance", "procurement"),
        "ct-nobody": (),
    }
    tags = [f"user:{user}"]
    tags.extend(f"role:{r}" for r in PERSONAS[user])
    tags.extend(f"group:{g}" for g in groups[user])
    return hashlib.sha256(",".join(sorted(tags)).encode()).hexdigest()


def check_gold(actual: dict[str, Any], user: str, i: int, route: str, turn: str) -> None:
    visible = user != "ct-nobody" and i < 48
    assert actual["route"] == route
    assert actual["cached"] == ("none" if turn == "cold" else "exact")
    (citation,) = actual["citations"]
    if route == "sql":
        assert actual["value"] == str(i % 4 if visible else 0)
        assert citation["unit"] == "records" and citation["aggregation"] == "count"
        assert citation["view"] == "kl.v_invoice"
        assert citation["filters"]["supplier_code"] == f"vendorID_{i:03}"
    else:
        assert actual["value"] is None
        assert citation["object_key"] == f"sup.fixture.vendorID_{i:03}"
        assert citation["found"] is visible
        assert (f"Synthetic Supplier {i:03}" in actual["text"]) is visible
    if not visible:
        assert "Synthetic Supplier" not in actual["text"]


def test_gold_rejects_mutated_count_scope_and_cache_state() -> None:
    count = {
        "route": "sql",
        "cached": "none",
        "value": "3",
        "text": "open invoices: count = 3 records.",
        "citations": [
            {
                "unit": "records",
                "aggregation": "count",
                "view": "kl.v_invoice",
                "filters": {"supplier_code": "vendorID_003"},
            }
        ],
    }
    check_gold(count, "ct-buyer", 3, "sql", "cold")
    with pytest.raises(AssertionError):
        check_gold(dict(count, value="4"), "ct-buyer", 3, "sql", "cold")
    with pytest.raises(AssertionError):
        check_gold(count, "ct-nobody", 3, "sql", "cold")
    with pytest.raises(AssertionError):
        check_gold(count, "ct-buyer", 3, "sql", "warm")


@pytest.mark.skipif(
    os.getenv("CT_KL_CACHE_NATIVE") != "1" or os.getenv("CT_KL_MULTIPERSONA") != "1",
    reason="explicit isolated native real HTTP, not an existing DB",
)
@pytest.mark.anyio
async def test_multipersona_served_gold(
    connect: Callable[..., Any], reader_settings: dict[str, str]
) -> None:
    pg = populate(connect)
    with connect() as owner:
        for i in range(48):
            for j in range(3):
                owner.execute(
                    "UPDATE ont.invoice SET outstanding_eur=%s WHERE id=%s",
                    (7 if j < i % 4 else 0, f"inv.fixture.{i}-{j}"),
                )
    settings = dict(reader_settings, KL_READER_POOL_SIZE="4")
    pool = make_reader_pool(settings)
    assert pool is not None
    raw: list[dict[str, Any]] = []
    expected_cache: set[tuple[str, str]] = set()
    expected_audit: Counter[tuple[str, str, str]] = Counter()
    traced = os.getenv("CT_KL_MULTIPERSONA_TRACE") == "1"
    audit_sink = (
        TimedAudit(lambda: connect_app(reader_settings))
        if traced
        else PgAuditSink(lambda: connect_app(reader_settings))
    )
    batch_stats: list[dict[str, Any]] = []
    with pool, wait_samples(connect, traced) as db_samples:
        service = KnowledgeService(
            open_backend(settings, connect=pool.connection), cache=DbAnswerCache(pool.connection)
        )
        app = build_app(
            service,
            issuer=support.ISSUER,
            jwks=support.jwks_cache(),
            users=load_users(),
            sink=audit_sink,
        )
        with support.live_server(app) as url, anyio.fail_after(120):
            async with AsyncExitStack() as sessions:
                clients = {
                    user: await sessions.enter_async_context(
                        support.mcp_session(url, support.token_for(user, roles))
                    )
                    for user, roles in PERSONAS.items()
                }

                async def ask(user: str, i: int, route: str, arm: str, turn: str) -> None:
                    q = question(i, route)
                    start = time.perf_counter_ns()
                    reply = await clients[user].call_tool("ask", {"question": q})
                    duration = time.perf_counter_ns() - start
                    assert not reply.is_error
                    actual = json.loads(support.result_text(reply))
                    check_gold(actual, user, i, route, turn)
                    raw.append(
                        {
                            "user": user,
                            "supplier": i,
                            "route": route,
                            "arm": arm,
                            "turn": turn,
                            "start_ns": start,
                            "duration_ns": duration,
                            "value": actual["value"],
                            "cache": actual["cached"],
                            **({"stages_ms": actual["timings_ms"]} if traced else {}),
                        }
                    )
                    expected_cache.add((expected_scope_hash(user), "KL2:" + q))
                    expected_audit[
                        user,
                        hashlib.sha256(q.encode()).hexdigest(),
                        "ok" if turn == "cold" else "cached",
                    ] += 1

                for arm, ids in ARMS.items():
                    order = [(i, route) for i in ids for route in ("lookup", "sql")]
                    random.Random(SEED).shuffle(order)
                    for turn in ("cold", "warm"):
                        for i, route in order:
                            if traced:
                                began = time.perf_counter_ns()
                                cpu_start = time.process_time_ns()
                                before = pool.get_stats()
                                cgroup_start = cpu_stat()
                            if arm == "sequential":
                                for user in PERSONAS:
                                    await ask(user, i, route, arm, turn)
                            else:
                                async with anyio.create_task_group() as concurrent:
                                    for user in PERSONAS:
                                        concurrent.start_soon(ask, user, i, route, arm, turn)
                            if traced:
                                after = pool.get_stats()
                                cgroup_end = cpu_stat()
                                batch_stats.append(
                                    {
                                        "arm": arm,
                                        "turn": turn,
                                        "route": route,
                                        "supplier": i,
                                        "start_ns": began,
                                        "end_ns": time.perf_counter_ns(),
                                        "process_cpu_ns": time.process_time_ns() - cpu_start,
                                        "pool_deltas": {
                                            k: after[k] - before.get(k, 0) for k in after
                                        },
                                        "cgroup_deltas": {
                                            k: cgroup_end[k] - cgroup_start[k]
                                            for k in cgroup_end
                                            if k in cgroup_start
                                        },
                                    }
                                )

            request = {
                "jsonrpc": "2.0",
                "id": 1000,
                "method": "tools/call",
                "params": {"name": "ask", "arguments": {"question": question(1, "sql")}},
            }
            async with httpx2.AsyncClient(trust_env=False) as http:
                bad = await http.post(
                    f"{url}/mcp",
                    json=request,
                    headers={
                        "Authorization": "Bearer " + support.foreign_key_token(),
                    },
                )
                assert bad.status_code == 401
                request["params"]["arguments"]["scope"] = "role:admin"
                refused = await http.post(
                    f"{url}/mcp",
                    json=request,
                    headers={
                        "Authorization": "Bearer " + support.token_for("ct-nobody"),
                    },
                )
                assert refused.status_code == 200 and refused.json()["error"]["code"] == -32602

    with connect() as owner:
        cache_rows = owner.execute(
            "SELECT scope_hash,question_norm FROM kl.answer_cache"
        ).fetchall()
        assert set(cache_rows) == expected_cache and len(cache_rows) == 128
        audit = owner.execute(
            "SELECT username,detail->>'question_sha256',outcome FROM kl.query_log "
            "WHERE tool='ask' AND outcome IN ('ok','cached')"
        ).fetchall()
        assert Counter(audit) == expected_audit and len(audit) == 256
        assert dict(
            owner.execute(
                "SELECT tool,count(*) FROM kl.query_log WHERE outcome='denied' GROUP BY tool"
            )
        ) == {"ask": 1, "auth": 1}
        assert owner.execute(
            "SELECT count(*) FROM kl.query_log WHERE outcome='error'"
        ).fetchone() == (0,)

    assert len(raw) == 256
    agg = {}
    for arm in ARMS:
        events = []
        for row in raw:
            if row["arm"] == arm:
                events.extend([(row["start_ns"], 1), (row["start_ns"] + row["duration_ns"], -1)])
        active = peak = 0
        for _, direction in sorted(events):
            active += direction
            peak = max(active, peak)
        assert peak == (1 if arm == "sequential" else 4)
        agg[arm] = {"peak_active_clients": peak}
        for route in ("lookup", "sql"):
            for turn in ("cold", "warm"):
                values = sorted(
                    r["duration_ns"]
                    for r in raw
                    if (r["arm"], r["route"], r["turn"]) == (arm, route, turn)
                )
                assert len(values) == 32 and values[0] > 0
                agg[arm][f"{route}_{turn}"] = {
                    "n": len(values),
                    "p50": values[15] / 1e6,
                    "p95": values[math.ceil(len(values) * 0.95) - 1] / 1e6,
                }
    origin = min(row["start_ns"] for row in raw)
    for row in raw:
        row["start_ns"] -= origin
    instrumentation: dict[str, Any] = {}
    if traced:
        assert isinstance(audit_sink, TimedAudit)
        assert len(audit_sink.samples) == 256 and len(batch_stats) == 64
        for batch in batch_stats:
            batch["start_ns"] -= origin
            batch["end_ns"] -= origin
        for sample in db_samples:
            sample["time_ns"] -= origin
        instrumentation = {
            "audit_writes": audit_sink.samples,
            "batches": batch_stats,
            "db_wait_samples": db_samples,
        }
    print(
        json.dumps(
            {
                "diagnostic": "multipersona-served-v1",
                "postgres": pg,
                "seed": SEED,
                "unit": "ns",
                "aggregate_ms": agg,
                "observed": raw,
                "cache_keys": len(cache_rows),
                "audit_ask_rows": len(audit),
                "denied_controls": 2,
                "errors": 0,
                **({"instrumentation": instrumentation} if traced else {}),
            },
            sort_keys=True,
        )
    )
