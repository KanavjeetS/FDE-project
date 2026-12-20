"""Graph traversal over the ontology edges and the document links (PHASE_8_PLAN D8, task 8.7).

A node is "type:key" in SQL. The walk is a recursive CTE over kl.v_ont_edge, in both directions,
bounded by depth (1 or 2). The documents are those that link to any visited node with a validated
link (kl.v_doc_link, so RLS on kl.doc_link applies). No free SQL: the statements are fixed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

OBJECT_TYPES: Final = frozenset({"supplier", "purchase_order", "invoice"})
MAX_DEPTH: Final = 2

WALK_SQL = """
WITH RECURSIVE edges AS (
    SELECT from_type || ':' || from_key AS a, to_type || ':' || to_key AS b
    FROM kl.v_ont_edge
),
walk(node, depth) AS (
    SELECT %s::text, 0
    UNION
    SELECT CASE WHEN e.a = w.node THEN e.b ELSE e.a END, w.depth + 1
    FROM walk AS w JOIN edges AS e ON e.a = w.node OR e.b = w.node
    WHERE w.depth < %s
)
SELECT node, MIN(depth) FROM walk GROUP BY node
"""

EDGES_SQL = """
SELECT from_type, from_key, to_type, to_key
FROM kl.v_ont_edge
WHERE from_type || ':' || from_key = ANY(%s) AND to_type || ':' || to_key = ANY(%s)
"""

DOCUMENTS_SQL = """
SELECT DISTINCT content_hash
FROM kl.v_doc_link
WHERE validated AND object_type || ':' || object_key = ANY(%s)
ORDER BY content_hash
"""


@dataclass(frozen=True)
class Graph:
    """Visited nodes as (type, key), the edges between them, and the linked document hashes."""

    nodes: tuple[tuple[str, str], ...]
    edges: tuple[tuple[str, str, str, str], ...]
    documents: tuple[str, ...]


def _split(node: str) -> tuple[str, str]:
    kind, _, key = node.partition(":")
    return kind, key


def traverse(cur: Any, object_type: str, object_key: str, *, depth: int = 1) -> Graph:
    """The neighbourhood of one ontology object, up to `depth` hops, and its linked documents."""
    if object_type not in OBJECT_TYPES:
        raise ValueError(f"unknown object type: {object_type!r}")
    if not 1 <= depth <= MAX_DEPTH:
        raise ValueError(f"depth must be 1 or {MAX_DEPTH}, got {depth}")
    start = f"{object_type}:{object_key}"
    cur.execute(WALK_SQL, (start, depth))
    nodes = {start}
    for node, _ in cur.fetchall():
        nodes.add(str(node))
    ordered = sorted(nodes)
    cur.execute(EDGES_SQL, (ordered, ordered))
    edges = tuple((str(a), str(b), str(c), str(d)) for a, b, c, d in cur.fetchall())
    cur.execute(DOCUMENTS_SQL, (ordered,))
    documents = tuple(str(row[0]) for row in cur.fetchall())
    return Graph(
        nodes=tuple(_split(node) for node in ordered),
        edges=edges,
        documents=documents,
    )
