"""Lexical retrieval: Postgres full-text ranking (ts_rank_cd) over kl.chunk.tsv (D4).

No pg_search extension is in the image, so this is ts_rank_cd, not BM25 proper. websearch_to_tsquery
takes any user text without a syntax error. The source URI is the first location the caller can see.
"""

from __future__ import annotations

from typing import Any

from ct_knowledge.retrieve.hits import Hit, from_row

SEARCH_SQL = """
SELECT c.chunk_id, c.content_hash, c.near_group_id,
       (SELECT l.source_uri FROM kl.doc_location AS l
         WHERE l.content_hash = c.content_hash AND l.principals && kl.current_principals()
         ORDER BY l.source_uri LIMIT 1) AS source_uri,
       c.text,
       ts_rank_cd(c.tsv, q.query) AS score
FROM kl.chunk AS c, websearch_to_tsquery('english', %s) AS q(query)
WHERE c.tsv @@ q.query
ORDER BY score DESC, c.chunk_id
LIMIT %s
"""


def search(cur: Any, query: str, *, limit: int = 50) -> list[Hit]:
    """The best chunks for the words in query, best first. Empty query gives no hits."""
    if not query.strip():
        return []
    cur.execute(SEARCH_SQL, (query, limit))
    return [from_row(row, "bm25") for row in cur.fetchall()]
