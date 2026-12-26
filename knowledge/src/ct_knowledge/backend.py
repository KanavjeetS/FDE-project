"""The knowledge backend over the kl.* tables, for the MCP server (task 8.8 over task 8.7).

Every read runs inside db.scoped for the caller's Scope, so Postgres row-level security does the
filtering: the principals come from the scope, never from the request. Ontology reads go through
the kl.v_* security_invoker views, which carry the role predicate (D5). No free SQL is built here:
metric SQL comes from metrics.build, and object lookups are fixed statements with bound values.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from ct_dataplane.db import REPO_ROOT, connect_app
from ct_knowledge import cache as cache_store
from ct_knowledge import graph, metrics, timing
from ct_knowledge.answer import Answer, GraphEvidence, MetricEvidence, ObjectEvidence, Passage
from ct_knowledge.auth import Scope
from ct_knowledge.db import scoped
from ct_knowledge.ingest.embed import Embedder, FastEmbedder
from ct_knowledge.retrieve import hybrid
from ct_knowledge.retrieve.rerank import FastReranker, Reranker

DEFAULT_MODEL_SUBDIR: Final = "data/work/models/hf"
RERANK_ON: Final = frozenset({"1", "true", "on", "yes"})
VALUE_COLUMNS: Final[dict[str, str | None]] = {
    "invoices_on_hold": "total_amount_eur",
    "open_invoice_value": "open_invoice_value_eur",
    "open_po_value": "open_po_value_eur",
    "invoices_by_status": "total_amount_eur",
    "documents_by_source": None,
    "invoice_summary": None,
    "open_po_summary": None,
}
# Fixed statements, one per kind. Ontology kinds read the role-guarded kl.v_* views.
OBJECT_SQL: Final[dict[str, str]] = {
    "supplier": (
        "SELECT id, name, vendor_code, blocked_for_invoices, rating FROM kl.v_supplier "
        "WHERE id = %(key)s OR vendor_code = %(key)s"
    ),
    "purchase_order": (
        "SELECT id, document_no, status, grand_total_eur, supplier_id, order_date "
        "FROM kl.v_purchase_order WHERE id = %(key)s OR document_no = %(key)s"
    ),
    "invoice": (
        "SELECT id, supplier_invoice_no, amount_eur, outstanding_eur, status, on_hold, "
        "hold_comment, due_date, posted_at, supplier_id FROM kl.v_invoice "
        "WHERE id = %(key)s OR supplier_invoice_no = %(key)s"
    ),
    "document": (
        "SELECT content_hash, title, status, source_system FROM kl.document "
        "WHERE content_hash = %(key)s OR title = %(key)s"
    ),
}
TRAVERSE_KINDS: Final = frozenset({"supplier", "purchase_order", "invoice"})

Connect = Callable[[], Any]


@contextmanager
def _reader(connect: Connect, scope: Scope, *, vector_search: bool = False) -> Iterator[Any]:
    """One connection and one scoped transaction, yielding its cursor."""
    with connect() as conn, scoped(conn, scope, vector_search=vector_search) as cur:
        yield cur


def _ordinals(cur: Any, chunk_ids: list[int]) -> dict[int, int]:
    if not chunk_ids:
        return {}
    cur.execute("SELECT chunk_id, ord FROM kl.chunk WHERE chunk_id = ANY(%s)", (chunk_ids,))
    return {int(chunk_id): int(ordinal) for chunk_id, ordinal in cur.fetchall()}


class DbBackend:
    """Retrieval, metrics, lookups and graph reads over kl.*, each as the caller's scope."""

    def __init__(
        self,
        connect: Connect,
        *,
        embedder: Embedder,
        catalog: Mapping[str, metrics.Metric],
        reranker: Reranker | None = None,
    ) -> None:
        self._connect = connect
        self._embedder = embedder
        self._catalog = catalog
        self._reranker = reranker

    def search(self, scope: Scope, query: str, k: int) -> list[Passage]:
        with timing.stage("embed"):
            vector = self._embedder.embed([query])[0]
        with _reader(self._connect, scope, vector_search=True) as cur, timing.stage("sql"):
            hits = hybrid.search(cur, query, vector, k=k, reranker=self._reranker)
            ordinals = _ordinals(cur, [hit.chunk_id for hit in hits])
        return [
            Passage(
                text=hit.text,
                source_uri=hit.source_uri,
                content_hash=hit.content_hash,
                ordinal=ordinals.get(hit.chunk_id, 0),
                score=float(hit.score),
            )
            for hit in hits
        ]

    def lookup(self, scope: Scope, kind: str, key: str) -> ObjectEvidence:
        with _reader(self._connect, scope) as cur, timing.stage("lookup"):
            cur.execute(OBJECT_SQL[kind], {"key": key})
            row = cur.fetchone()
            names = [column.name for column in cur.description or []]
        if row is None:
            return ObjectEvidence(kind=kind, key=key, found=False, fields={})
        return ObjectEvidence(
            kind=kind, key=key, found=True, fields=dict(zip(names, row, strict=True))
        )

    def metric(self, scope: Scope, name: str, params: Mapping[str, Any]) -> MetricEvidence:
        sql, values = metrics.build(name, params, self._catalog)
        with _reader(self._connect, scope) as cur, timing.stage("sql"):
            cur.execute(sql, values)
            names = [column.name for column in cur.description or []]
            rows = tuple(dict(zip(names, row, strict=True)) for row in cur.fetchall())
        return MetricEvidence(
            name=name,
            view={
                "invoice_summary": "kl.v_invoice",
                "open_invoice_value": "kl.v_invoice",
                "open_po_summary": "kl.v_purchase_order",
            }.get(name, f"kl.v_metric_{name}"),
            rows=rows,
            value_column=VALUE_COLUMNS[name],
        )

    def neighbours(self, scope: Scope, kind: str, key: str, depth: int) -> GraphEvidence:
        if kind not in TRAVERSE_KINDS:
            raise ValueError("traverse takes a supplier, purchase_order or invoice")
        with _reader(self._connect, scope) as cur, timing.stage("graph"):
            found = graph.traverse(cur, kind, key, depth=depth)
        nodes: list[dict[str, Any]] = [
            {"type": node_type, "key": node_key}
            for node_type, node_key in found.nodes
            if (node_type, node_key) != (kind, key)
        ]
        nodes.extend({"type": "document", "key": content_hash} for content_hash in found.documents)
        return GraphEvidence(kind=kind, key=key, neighbours=tuple(nodes))

    def sources(self, scope: Scope) -> list[dict[str, Any]]:
        with _reader(self._connect, scope) as cur:
            cur.execute(
                "SELECT source_system, document_count FROM kl.v_metric_documents_by_source "
                "ORDER BY source_system"
            )
            rows = cur.fetchall()
        return [
            {"source_system": str(system), "document_count": int(count)} for system, count in rows
        ]


class DbAnswerCache:
    """The exact answer cache (D9) in kl.answer_cache, keyed by scope and data version."""

    def __init__(self, connect: Connect) -> None:
        self._connect = connect

    def get(self, scope: Scope, question: str) -> tuple[int, Answer | None]:
        with _reader(self._connect, scope) as cur:
            generation, stored = cache_store.get_current(cur, scope, question)
        return generation, None if stored is None else answer_from_dict(stored)

    def put(self, scope: Scope, question: str, generation: int, answer: Answer) -> None:
        with _reader(self._connect, scope) as cur:
            cache_store.put(cur, scope, question, generation, answer.to_dict())


def answer_from_dict(stored: Mapping[str, Any]) -> Answer:
    """Rebuild a cached answer; the cache stores what Answer.to_dict wrote."""
    value = stored.get("value")
    return Answer(
        route=str(stored["route"]),
        text=str(stored["text"]),
        citations=tuple(dict(citation) for citation in stored.get("citations", [])),
        value=None if value is None else Decimal(str(value)),
        timings_ms={
            str(name): float(ms) for name, ms in dict(stored.get("timings_ms", {})).items()
        },
        cached="none",
    )


def model_dir(values: Mapping[str, str]) -> Path:
    """KL_MODEL_DIR, relative to the repo root; the pinned models live under it (D2)."""
    configured = values.get("KL_MODEL_DIR", "").strip() or DEFAULT_MODEL_SUBDIR
    path = Path(configured)
    return path if path.is_absolute() else REPO_ROOT / path


def open_backend(
    values: Mapping[str, str], *, embedder: Embedder | None = None, connect: Connect | None = None
) -> DbBackend:
    """The backend the server runs: the app role's connections, the pinned embedder, the reranker
    only when KL_RERANK is on. The models load on first use, not here."""
    directory = model_dir(values)
    rerank_on = values.get("KL_RERANK", "0").strip().lower() in RERANK_ON
    reranker: Reranker | None = FastReranker(directory) if rerank_on else None
    return DbBackend(
        connect if connect is not None else lambda: connect_app(values),
        embedder=embedder if embedder is not None else FastEmbedder(directory),
        catalog=metrics.load_catalog(),
        reranker=reranker,
    )
