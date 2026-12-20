"""Semantic retrieval: cosine distance on kl.chunk.embedding (D4, D13).

Modes: hnsw (the default, index scan with iterative scans so a narrow scope still fills the page),
exact (index scans off for the statement, the B0 baseline), halfvec (compare in half precision,
which uses the bench's expression index when it exists).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from ct_knowledge.ingest.embed import DIM
from ct_knowledge.retrieve.hits import Hit, from_row

Mode = Literal["exact", "hnsw", "halfvec"]
MODES: frozenset[str] = frozenset({"exact", "hnsw", "halfvec"})

HNSW_SQL = """
SELECT c.chunk_id, c.content_hash, c.near_group_id,
       (SELECT l.source_uri FROM kl.doc_location AS l
         WHERE l.content_hash = c.content_hash AND l.principals && kl.current_principals()
         ORDER BY l.source_uri LIMIT 1) AS source_uri,
       c.text,
       1 - (c.embedding <=> %s::vector) AS score
FROM kl.chunk AS c
ORDER BY c.embedding <=> %s::vector, c.chunk_id
LIMIT %s
"""

HALFVEC_SQL = """
SELECT c.chunk_id, c.content_hash, c.near_group_id,
       (SELECT l.source_uri FROM kl.doc_location AS l
         WHERE l.content_hash = c.content_hash AND l.principals && kl.current_principals()
         ORDER BY l.source_uri LIMIT 1) AS source_uri,
       c.text,
       1 - (c.embedding::halfvec(384) <=> %s::halfvec(384)) AS score
FROM kl.chunk AS c
ORDER BY c.embedding::halfvec(384) <=> %s::halfvec(384), c.chunk_id
LIMIT %s
"""


def _literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def search(cur: Any, vector: Sequence[float], *, limit: int = 50, mode: Mode = "hnsw") -> list[Hit]:
    """The chunks nearest to vector by cosine similarity, most similar first."""
    if mode not in MODES:
        raise ValueError(f"unknown vector mode: {mode!r}")
    if len(vector) != DIM:
        raise ValueError(f"the query vector must have {DIM} values, got {len(vector)}")
    literal = _literal(vector)
    if mode == "exact":
        cur.execute("SET LOCAL enable_indexscan = off")
        cur.execute("SET LOCAL enable_bitmapscan = off")
        cur.execute(HNSW_SQL, (literal, literal, limit))
    elif mode == "halfvec":
        cur.execute(HALFVEC_SQL, (literal, literal, limit))
    else:
        cur.execute(HNSW_SQL, (literal, literal, limit))
    return [from_row(row, "vector") for row in cur.fetchall()]
