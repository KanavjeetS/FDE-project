"""The ablation rows B0 to B8 (PHASE_8_PLAN section 4, task 8.9). One change per row, on top of the
row above.

B0 to B2 run as the owner role, which has no row-level security, and filter by the caller's
principals
after the search, as the naive pipeline does. B3 and B4 run as the reader role through db.scoped, so
RLS filters inside the search. B5 needs the reranker model; without it the row is reported skipped.
B6 adds the router (the same routes the MCP server takes). B7 adds the caches. B8 uses the halfvec
index. No row calls an LLM: every answer is extractive and LLM tokens are 0.

Quality is judged on the first pass of each row. Latency is the measured pass; for B7 and B8 that is
the repeat pass, served from the cache, and the first pass is kept as cold latency.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from ct_dataplane.db import connect_app
from ct_knowledge import cache as cache_store
from ct_knowledge import metrics, router
from ct_knowledge.answer import metric_value
from ct_knowledge.auth import Scope
from ct_knowledge.backend import DbBackend, model_dir
from ct_knowledge.bench.common import (
    BENCH_USERS,
    CENT,
    POOL,
    WARM_QUESTIONS,
    K,
    Question,
    doc_key,
    mean,
    naive_total,
    percentile,
    scope_for,
)
from ct_knowledge.db import scoped
from ct_knowledge.ingest.embed import Embedder
from ct_knowledge.retrieve import fuse, hybrid, rerank, vector
from ct_knowledge.retrieve.hits import Hit

ROW_IDS: Final[tuple[str, ...]] = ("B0", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8")
ROW_CHANGES: Final[dict[str, str]] = {
    "B0": "Naive: exact vector scan, permission filter after the search, no dedup, top 10",
    "B1": "+ HNSW index",
    "B2": "+ collapse by near group and content hash (pool 50, after the search)",
    "B3": "+ permission pre-filter in SQL (RLS, GIN, iterative HNSW scan)",
    "B4": "+ BM25 with reciprocal rank fusion (hybrid)",
    "B5": "+ cross-encoder rerank of the top 50",
    "B6": "+ router (lookup, SQL metric, graph, hybrid)",
    "B7": "+ caches (exact, semantic, precomputed)",
    "B8": "+ halfvec expression index",
}
HNSW_INDEX: Final = "kl.chunk_embedding_hnsw_idx"
HALFVEC_INDEX: Final = "kl.chunk_embedding_halfvec_hnsw_idx"
HALFVEC_DDL: Final = (
    "CREATE INDEX IF NOT EXISTS chunk_embedding_halfvec_hnsw_idx ON kl.chunk "
    "USING hnsw ((embedding::halfvec(384)) halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)"
)
NAIVE_SQL: Final = (
    "SELECT c.content_hash, c.near_group_id, c.principals, c.text "
    "FROM kl.chunk AS c ORDER BY c.embedding <=> %s::vector, c.chunk_id LIMIT %s"
)
RERANKER_MARKER: Final = "ms-marco"


@dataclass(frozen=True)
class Outcome:
    """What one question returned: the content hashes in rank order, the value, the route taken."""

    route: str
    hashes: tuple[str, ...] = ()
    value: Decimal | None = None
    cached: str = "none"


@dataclass(frozen=True)
class Call:
    """One (question, user) run: its outcome and its wall-clock time."""

    question: Question
    username: str
    outcome: Outcome
    ms: float


class CountingEmbedder:
    """Wraps the pinned embedder and counts the embed calls a row makes."""

    def __init__(self, inner: Embedder) -> None:
        self._inner = inner
        self.calls = 0

    @property
    def dim(self) -> int:
        return self._inner.dim

    @property
    def model_id(self) -> str:
        return self._inner.model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        return self._inner.embed(list(texts))


@dataclass
class Context:
    """The connections and services one benchmark run uses, opened once by run_rows."""

    owner: Any
    app: Any
    values: Mapping[str, str]
    embedder: CountingEmbedder
    backend: DbBackend
    doc_map: dict[str, str]
    version: int
    scopes: dict[str, Scope]
    reranker: rerank.Reranker | None = None

    def embed(self, text: str) -> list[float]:
        return list(self.embedder.embed([text])[0])


def _literal(vec: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in vec) + "]"


def _owner_rows(ctx: Context, vec: Sequence[float], limit: int, *, exact: bool) -> list[Any]:
    with ctx.owner.transaction(), ctx.owner.cursor() as cur:
        if exact:
            cur.execute("SET LOCAL enable_indexscan = off")
            cur.execute("SET LOCAL enable_bitmapscan = off")
        cur.execute(NAIVE_SQL, (_literal(vec), limit))
        return list(cur.fetchall())


def _passages(q: Question, pairs: Sequence[tuple[str, str]]) -> Outcome:
    """A passage list answered the naive way: its hashes, and the summed total for structured
    questions."""
    value = naive_total([text for _, text in pairs], q.text) if q.kind == "structured" else None
    return Outcome(route="hybrid", hashes=tuple(content for content, _ in pairs), value=value)


def _hits(q: Question, hits: Sequence[Hit]) -> Outcome:
    return _passages(q, [(hit.content_hash, hit.text) for hit in hits])


def _collapse_rows(rows: Sequence[Any]) -> list[Any]:
    seen: set[str] = set()
    kept: list[Any] = []
    for row in rows:
        group = str(row[1] or row[0])
        if group in seen:
            continue
        seen.add(group)
        kept.append(row)
    return kept


def _row_b0(ctx: Context, q: Question, scope: Scope) -> Outcome:
    rows = _owner_rows(ctx, ctx.embed(q.text), K, exact=True)
    kept = [row for row in rows if set(row[2]) & scope.principals]
    return _passages(q, [(row[0], row[3]) for row in kept])


def _row_b1(ctx: Context, q: Question, scope: Scope) -> Outcome:
    rows = _owner_rows(ctx, ctx.embed(q.text), K, exact=False)
    kept = [row for row in rows if set(row[2]) & scope.principals]
    return _passages(q, [(row[0], row[3]) for row in kept])


def _row_b2(ctx: Context, q: Question, scope: Scope) -> Outcome:
    rows = _owner_rows(ctx, ctx.embed(q.text), POOL, exact=False)
    kept = [row for row in rows if set(row[2]) & scope.principals]
    top = _collapse_rows(kept)[:K]
    return _passages(q, [(row[0], row[3]) for row in top])


def _row_b3(ctx: Context, q: Question, scope: Scope) -> Outcome:
    vec = ctx.embed(q.text)
    with scoped(ctx.app, scope) as cur:
        hits = vector.search(cur, vec, limit=POOL, mode="hnsw")
    return _hits(q, fuse.collapse(hits)[:K])


def _row_b4(ctx: Context, q: Question, scope: Scope) -> Outcome:
    vec = ctx.embed(q.text)
    with scoped(ctx.app, scope) as cur:
        hits = hybrid.search(cur, q.text, vec, k=K)
    return _hits(q, hits)


def _row_b5(ctx: Context, q: Question, scope: Scope) -> Outcome:
    vec = ctx.embed(q.text)
    with scoped(ctx.app, scope) as cur:
        hits = hybrid.search(cur, q.text, vec, k=POOL)
    reranked = rerank.rerank(q.text, hits, ctx.reranker, top=POOL) if ctx.reranker else hits
    return _hits(q, reranked[:K])


def _lookup_outcome(ctx: Context, scope: Scope, pairs: Sequence[tuple[str, str]]) -> Outcome:
    """A lookup's evidence for the bench: each record that exists for this scope contributes the
    documents it is linked to (a document id contributes itself). The record itself is not a
    passage, so without this the lookup pair could never be judged a hit."""
    hashes: list[str] = []
    for kind, key in pairs:
        found = ctx.backend.lookup(scope, kind, key)
        if not found.found:
            continue
        if kind == "document":
            hashes.append(str(found.fields["content_hash"]))
            continue
        graph = ctx.backend.neighbours(scope, kind, key, 1)
        hashes.extend(
            str(node["key"]) for node in graph.neighbours if node.get("type") == "document"
        )
    return Outcome(route="lookup", hashes=tuple(dict.fromkeys(hashes)))


def _gather(
    ctx: Context,
    scope: Scope,
    route: router.Route,
    text: str,
    vec: Sequence[float] | None,
    mode: str,
) -> Outcome:
    """The router's routes as the MCP server takes them, with k = 10 for passage search."""
    if route.kind == "composite":
        parts = [_gather(ctx, scope, part, text, vec, mode) for part in route.parts]
        hashes = tuple(dict.fromkeys(h for part in parts for h in part.hashes))
        value = next((part.value for part in parts if part.value is not None), None)
        return Outcome(route="composite", hashes=hashes, value=value)
    if route.kind == "sql":
        params = route.params.get("params") or {}
        evidence = ctx.backend.metric(scope, str(route.params["metric"]), params)
        return Outcome(route="sql", value=metric_value(evidence))
    if route.kind == "lookup":
        return _lookup_outcome(ctx, scope, _entity_pairs(route.params.get("entities", {})))
    if route.kind == "graph":
        pairs = _entity_pairs(route.params.get("entities", {}))
        if not pairs:
            return Outcome(route="graph")
        found = ctx.backend.neighbours(scope, pairs[0][0], pairs[0][1], 1)
        documents = tuple(
            str(node["key"]) for node in found.neighbours if node.get("type") == "document"
        )
        return Outcome(route="graph", hashes=documents)
    query_vec = list(vec) if vec is not None else ctx.embed(text)
    with scoped(ctx.app, scope) as cur:
        hits = hybrid.search(cur, text, query_vec, k=K, vector_mode=mode)  # type: ignore[arg-type]
    return Outcome(route="hybrid", hashes=tuple(hit.content_hash for hit in hits))


def _entity_pairs(entities: Mapping[str, Sequence[str]]) -> list[tuple[str, str]]:
    return [
        (kind, key)
        for kind in ("supplier", "purchase_order", "invoice", "document")
        for key in entities.get(kind, [])
    ]


def _row_b6(ctx: Context, q: Question, scope: Scope) -> Outcome:
    return _gather(ctx, scope, router.route(q.text), q.text, None, "hnsw")


def _stored(outcome: Outcome) -> dict[str, Any]:
    return {
        "route": outcome.route,
        "text": "",
        "citations": [{"type": "passage", "content_hash": h} for h in outcome.hashes],
        "value": None if outcome.value is None else str(outcome.value),
        "timings_ms": {},
        "cached": "none",
    }


def _from_stored(stored: Mapping[str, Any], state: str) -> Outcome:
    hashes = tuple(
        str(citation["content_hash"])
        for citation in stored.get("citations", [])
        if citation.get("content_hash")
    )
    value = stored.get("value")
    return Outcome(
        route=str(stored["route"]),
        hashes=hashes,
        value=None if value is None else Decimal(str(value)),
        cached=state,
    )


def _cached_gather(ctx: Context, q: Question, scope: Scope, mode: str) -> Outcome:
    """The exact cache, then the semantic cache (no entity or number in the question), then the
    route."""
    with scoped(ctx.app, scope) as cur:
        version = cache_store.data_version(cur)
        stored = cache_store.get_exact(cur, scope, q.text, version)
    if stored is not None:
        return _from_stored(stored, "precomputed" if q.id in WARM_QUESTIONS else "exact")
    vec = ctx.embed(q.text)
    if not cache_store.has_entity(q.text):
        with scoped(ctx.app, scope) as cur:
            similar = cache_store.get_semantic(cur, scope, vec, version)
        if similar is not None:
            return _from_stored(similar, "semantic")
    outcome = _gather(ctx, scope, router.route(q.text), q.text, vec, mode)
    with scoped(ctx.app, scope) as cur:
        cache_store.put(cur, scope, q.text, version, _stored(outcome), vector=vec)
    return outcome


def _row_b7(ctx: Context, q: Question, scope: Scope) -> Outcome:
    return _cached_gather(ctx, q, scope, "hnsw")


def _row_b8(ctx: Context, q: Question, scope: Scope) -> Outcome:
    return _cached_gather(ctx, q, scope, "halfvec")


ROW_FNS: Final[dict[str, Callable[[Context, Question, Scope], Outcome]]] = {
    "B0": _row_b0,
    "B1": _row_b1,
    "B2": _row_b2,
    "B3": _row_b3,
    "B4": _row_b4,
    "B5": _row_b5,
    "B6": _row_b6,
    "B7": _row_b7,
    "B8": _row_b8,
}


def reranker_present(values: Mapping[str, str]) -> bool:
    """True when the cross-encoder folder is in KL_MODEL_DIR (its download needs approval)."""
    root = model_dir(values)
    return root.is_dir() and any(RERANKER_MARKER in path.name for path in root.rglob("*"))


def judge(call: Call, doc_map: Mapping[str, str]) -> dict[str, Any]:
    """Score one call against its question and user: hit, reciprocal rank, coverage, leaks,
    value."""
    q = call.question
    keys = [doc_key(h, doc_map) for h in call.outcome.hashes]
    distinct = list(dict.fromkeys(keys))
    top = distinct[:K]
    expected = set(q.expected_docs)
    result: dict[str, Any] = {
        "route": call.outcome.route,
        "distinct": len(top),
        "short": len(distinct) < K,
        "eval": False,
        "hit": False,
        "rr": 0.0,
        "coverage": 0.0,
        "leak_check": False,
        "leak": False,
        "struct_eval": False,
        "struct_ok": False,
    }
    if expected and call.username in q.allowed:
        found = expected & set(top)
        rank = next((i + 1 for i, key in enumerate(top) if key in expected), None)
        result.update(
            eval=True,
            hit=bool(found),
            rr=0.0 if rank is None else 1.0 / rank,
            coverage=len(found) / min(len(expected), K),
        )
    if expected and call.username in q.denied:
        result.update(leak_check=True, leak=bool(expected & set(distinct)))
    if q.expected_value is not None and call.username in q.allowed:
        value = call.outcome.value
        result.update(
            struct_eval=True,
            struct_ok=value is not None and value.quantize(CENT) == q.expected_value,
        )
    return result


def _summarise(
    row_id: str, latency_calls: list[Call], quality_calls: list[Call], ctx: Context, embeds: int
) -> dict[str, Any]:
    judged = [judge(call, ctx.doc_map) for call in quality_calls]
    evals = [j for j in judged if j["eval"]]
    structured = [j for j in judged if j["struct_eval"]]
    leak_checks = [j for j in judged if j["leak_check"]]
    hybrid_calls = [j for j in judged if j["route"] == "hybrid"]
    latencies = [call.ms for call in latency_calls]
    states = Counter(call.outcome.cached for call in latency_calls)
    return {
        "id": row_id,
        "change": ROW_CHANGES[row_id],
        "status": "measured",
        "pairs": len(latency_calls),
        "p50_ms": percentile(latencies, 50),
        "p95_ms": percentile(latencies, 95),
        "hit_at_10": mean([1.0 if j["hit"] else 0.0 for j in evals]),
        "mrr": mean([j["rr"] for j in evals]),
        "expected_coverage_at_10": mean([j["coverage"] for j in evals]),
        "eval_pairs": len(evals),
        "distinct_docs_top10": mean([float(j["distinct"]) for j in hybrid_calls]),
        "short_results": sum(1 for j in hybrid_calls if j["short"]),
        "retrieval_pairs": len(hybrid_calls),
        "leaks": sum(1 for j in leak_checks if j["leak"]),
        "leak_checks": len(leak_checks),
        "structured_pairs": len(structured),
        "structured_correct": sum(1 for j in structured if j["struct_ok"]),
        "structured_accuracy": mean([1.0 if j["struct_ok"] else 0.0 for j in structured]),
        "embed_calls": embeds,
        "llm_tokens": 0,
        "cache": dict(states),
    }


def _index_bytes(owner: Any, name: str) -> int | None:
    with owner.transaction(), owner.cursor() as cur:
        cur.execute("SELECT pg_relation_size(to_regclass(%s))", (name,))
        row = cur.fetchone()
    return None if row is None or row[0] is None else int(row[0])


def _purge_cache(owner: Any, version: int) -> None:
    with owner.transaction(), owner.cursor() as cur:
        cur.execute("DELETE FROM kl.answer_cache WHERE data_version = %s", (version,))


def _measure(
    ctx: Context,
    fn: Callable[[Context, Question, Scope], Outcome],
    pairs: list[tuple[Question, str]],
) -> tuple[list[Call], int]:
    before = ctx.embedder.calls
    calls: list[Call] = []
    for q, username in pairs:
        scope = ctx.scopes[username]
        started = time.perf_counter()
        outcome = fn(ctx, q, scope)
        calls.append(Call(q, username, outcome, (time.perf_counter() - started) * 1000))
    return calls, ctx.embedder.calls - before


def make_context(
    values: Mapping[str, str],
    users: Mapping[str, Any],
    doc_map: dict[str, str],
    *,
    owner: Any,
    app: Any,
    embedder: Embedder,
    reranker: rerank.Reranker | None = None,
) -> Context:
    """The shared state for the rows: the owner and reader connections, the counting embedder, the
    version."""
    counting = CountingEmbedder(embedder)
    with owner.transaction(), owner.cursor() as cur:
        cur.execute("SELECT version FROM kl.data_version WHERE id = 1")
        version_row = cur.fetchone()
    backend = DbBackend(
        lambda: connect_app(values),
        embedder=counting,
        catalog=metrics.load_catalog(),
        reranker=reranker,
    )
    counting.embed(["warm up the query model"])  # loads the ONNX session before any timing
    counting.calls = 0
    return Context(
        owner=owner,
        app=app,
        values=values,
        embedder=counting,
        backend=backend,
        doc_map=doc_map,
        version=int(version_row[0]) if version_row else 0,
        scopes={username: scope_for(username, users) for username in BENCH_USERS},
        reranker=reranker,
    )


def run_rows(
    ctx: Context,
    questions: list[Question],
    *,
    rows: Sequence[str] = ROW_IDS,
) -> list[dict[str, Any]]:
    """Run the requested rows over every question for each bench user, in ablation order."""
    pairs = [(q, username) for q in questions for username in BENCH_USERS]
    return [_run_one(ctx, row_id, pairs, ctx.reranker) for row_id in rows]


def _run_one(
    ctx: Context, row_id: str, pairs: list[tuple[Question, str]], reranker: rerank.Reranker | None
) -> dict[str, Any]:
    if row_id == "B5" and reranker is None:
        return {
            "id": row_id,
            "change": ROW_CHANGES[row_id],
            "status": "skipped",
            "reason": "reranker model not in KL_MODEL_DIR; its download needs APPROVE_DOWNLOAD=yes",
        }
    fn = ROW_FNS[row_id]
    if row_id == "B8":
        with ctx.owner.transaction(), ctx.owner.cursor() as cur:
            cur.execute(HALFVEC_DDL)
    if row_id in ("B7", "B8"):
        _purge_cache(ctx.owner, ctx.version)
        warm = [(q, u) for q, u in pairs if q.id in WARM_QUESTIONS]
        _measure(ctx, fn, warm)  # precomputed answers: warmed, not measured
        first, first_embeds = _measure(ctx, fn, pairs)
        repeat, repeat_embeds = _measure(ctx, fn, pairs)
        row = _summarise(row_id, repeat, first, ctx, repeat_embeds)
        row["cold_p50_ms"] = percentile([c.ms for c in first], 50)
        row["cold_p95_ms"] = percentile([c.ms for c in first], 95)
        row["cold_embed_calls"] = first_embeds
    else:
        measured, embeds = _measure(ctx, fn, pairs)
        row = _summarise(row_id, measured, measured, ctx, embeds)
    if row_id == "B8":
        row["index"] = HALFVEC_INDEX
        row["index_bytes"] = _index_bytes(ctx.owner, HALFVEC_INDEX)
    elif row_id == "B0":
        row["index"] = "none (exact scan, enable_indexscan off)"
        row["index_bytes"] = 0
    else:
        row["index"] = HNSW_INDEX
        row["index_bytes"] = _index_bytes(ctx.owner, HNSW_INDEX)
    return row
