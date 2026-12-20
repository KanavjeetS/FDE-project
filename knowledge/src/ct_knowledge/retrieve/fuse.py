"""Fusion of the lexical and semantic rankings, and collapse by document (PHASE_8_PLAN D9, D12).

RRF (reciprocal rank fusion) needs no score calibration: a chunk scores the sum of 1 / (k + rank)
over the rankings that found it, so a chunk both methods find rises to the top. collapse keeps the
best copy of each near group (or of each document), so near copies do not crowd the top 10.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from ct_knowledge.retrieve.hits import Hit

RRF_K: int = 60


def rrf(rankings: Sequence[Sequence[Hit]], *, k: int = RRF_K, limit: int = 50) -> list[Hit]:
    """The chunks of every ranking, ordered by their summed reciprocal ranks (ties by chunk id)."""
    scores: dict[int, float] = {}
    first: dict[int, Hit] = {}
    stages: dict[int, dict[str, float]] = {}
    for ranking in rankings:
        for rank, hit in enumerate(ranking, start=1):
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (k + rank)
            first.setdefault(hit.chunk_id, hit)
            stages.setdefault(hit.chunk_id, {}).update(hit.stage_scores)
    order = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:limit]
    return [
        replace(
            first[chunk_id],
            score=scores[chunk_id],
            stage_scores={**stages[chunk_id], "rrf": scores[chunk_id]},
        )
        for chunk_id in order
    ]


def collapse(hits: Sequence[Hit]) -> list[Hit]:
    """Keep the first hit of each near group, or of each document when it has no group."""
    seen: set[str] = set()
    kept: list[Hit] = []
    for hit in hits:
        key = hit.near_group_id or hit.content_hash
        if key in seen:
            continue
        seen.add(key)
        kept.append(hit)
    return kept
