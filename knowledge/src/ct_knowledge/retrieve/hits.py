"""The hit a retrieval stage returns (PHASE_8_PLAN section 5 contract)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    """One chunk found for a question. stage_scores keeps each stage's own score."""

    chunk_id: int
    content_hash: str
    near_group_id: str | None
    source_uri: str
    text: str
    score: float
    stage_scores: dict[str, float]


def from_row(row: tuple[object, ...], stage: str) -> Hit:
    """A hit from a row: chunk_id, content_hash, near_group_id, source_uri, text, score."""
    chunk_id, content_hash, near_group, source_uri, text, score = row
    value = float(score)  # type: ignore[arg-type]  # numeric from SQL
    return Hit(
        chunk_id=int(chunk_id),  # type: ignore[call-overload]
        content_hash=str(content_hash),
        near_group_id=None if near_group is None else str(near_group),
        source_uri=str(source_uri),
        text=str(text),
        score=value,
        stage_scores={stage: value},
    )
