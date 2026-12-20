"""Optional cross-encoder rerank of the top hits (PHASE_8_PLAN D3, switched by KL_RERANK=1).

The model is Xenova/ms-marco-MiniLM-L-6-v2 through fastembed, loaded on first use. It is off by
default. If its download is refused or its p95 breaks the budget, the bench records "skipped".
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final, Protocol

from ct_knowledge.retrieve.hits import Hit

RERANK_MODEL: Final = "Xenova/ms-marco-MiniLM-L-6-v2"
THREADS: Final = 4
TOP: Final = 50


class Reranker(Protocol):
    """Scores each passage against the query: higher is more relevant."""

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


def _create_reranker(model_dir: Path, threads: int) -> Any:
    from fastembed.rerank.cross_encoder import TextCrossEncoder  # lazy: large import

    return TextCrossEncoder(model_name=RERANK_MODEL, cache_dir=str(model_dir), threads=threads)


class FastReranker:
    """fastembed's cross-encoder over the given model directory. Loads the model on first use."""

    def __init__(self, model_dir: Path, *, threads: int = THREADS) -> None:
        self._dir = model_dir
        self._threads = threads
        self._model: Any = None

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        if self._model is None:
            self._model = _create_reranker(self._dir, self._threads)
        return [float(value) for value in self._model.rerank(query, list(passages))]


def rerank(query: str, hits: Sequence[Hit], reranker: Reranker, *, top: int = TOP) -> list[Hit]:
    """Reorder the first `top` hits by the reranker; the rest keep their order after them."""
    if not hits:
        return []
    head, tail = list(hits[:top]), list(hits[top:])
    scores = reranker.score(query, [hit.text for hit in head])
    ordered = sorted(zip(head, scores, strict=True), key=lambda pair: (-pair[1], pair[0].chunk_id))
    reranked = [
        replace(hit, score=value, stage_scores={**hit.stage_scores, "rerank": value})
        for hit, value in ordered
    ]
    return reranked + tail
