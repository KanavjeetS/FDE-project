"""Hybrid retrieval: BM25 and vector on one scoped cursor, fused, collapsed, reranked (D4).

Both stages run inside the same db.scoped transaction, so the caller's principals filter each one
in the database. The pool is the depth each method contributes; k is what is returned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ct_knowledge import timing
from ct_knowledge.retrieve import bm25, fuse, rerank, vector
from ct_knowledge.retrieve.hits import Hit

POOL: int = 50


def search(
    cur: Any,
    question: str,
    vec: Sequence[float],
    *,
    k: int = 10,
    reranker: rerank.Reranker | None = None,
    vector_mode: vector.Mode = "hnsw",
    pool: int = POOL,
) -> list[Hit]:
    """The k best distinct documents for a question, from lexical and semantic evidence."""
    lexical = bm25.search(cur, question, limit=pool)
    semantic = vector.search(cur, vec, limit=pool, mode=vector_mode)
    collapsed = fuse.collapse(fuse.rrf([lexical, semantic], limit=pool))
    if reranker is not None:
        with timing.stage("rerank"):
            collapsed = rerank.rerank(question, collapsed, reranker)
    return collapsed[:k]
