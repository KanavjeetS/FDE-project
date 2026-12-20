"""Live retrieval checks against the dev database (task 8.7). Skipped unless CT_KL_SCRATCH=1.

Needs the core stack up and a completed ingest (python -m ct_knowledge.ingest.pipeline). These check
what the offline tests cannot: the Python scope hash equals the database one, RLS limits what a
scope sees, and BM25 and vector search return hits after an ingest.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest

from ct_knowledge import cache, db
from ct_knowledge.auth import Scope
from ct_knowledge.retrieve import bm25, vector

ENABLED: Final = os.environ.get("CT_KL_SCRATCH") == "1"
ACL_PATH: Final = Path(__file__).resolve().parents[2] / "data/raw/enterprise/acl.jsonl"
UNRELATED: Final = Scope(username="ct-nobody", principals=frozenset({"user:ct-nobody"}))
VECTOR: Final = [0.05] * 384

pytestmark = pytest.mark.skipif(not ENABLED, reason="live test: set CT_KL_SCRATCH=1")


@pytest.fixture
def conn() -> Iterator[Any]:
    from ct_dataplane.db import connect_app, settings

    connection = connect_app(settings())
    try:
        yield connection
    finally:
        connection.close()


def _corpus_scope() -> Scope:
    """A scope holding every principal of one document location, so it can see that document."""
    with ACL_PATH.open(encoding="utf-8") as handle:
        first = json.loads(next(handle))
    principals = frozenset(first["principals"])
    assert principals, "the sidecar gives every location at least one principal"
    return Scope(username="ct-live", principals=principals)


def test_python_scope_hash_equals_the_database_hash(conn: Any) -> None:
    scope = _corpus_scope()
    with db.scoped(conn, scope) as cur:
        cur.execute("SELECT kl.current_scope_hash()")
        row = cur.fetchone()
    assert row is not None and row[0] == scope.hash()


def test_an_unrelated_scope_sees_no_chunks(conn: Any) -> None:
    with db.scoped(conn, UNRELATED) as cur:
        cur.execute("SELECT count(*) FROM kl.chunk")
        assert cur.fetchone()[0] == 0


def test_bm25_and_vector_return_hits_for_the_scope_that_owns_the_data(conn: Any) -> None:
    with db.scoped(conn, _corpus_scope()) as cur:
        lexical = bm25.search(cur, "invoice payment terms", limit=5)
        semantic = vector.search(cur, VECTOR, limit=5)
    assert lexical and semantic
    assert all(hit.source_uri for hit in lexical + semantic)


def test_answer_cache_round_trips_for_the_same_scope_and_version(conn: Any) -> None:
    scope = _corpus_scope()
    question = "kl live cache check for the retrieval test"
    with db.scoped(conn, scope) as cur:
        version = cache.data_version(cur)
        cache.put(cur, scope, question, version, {"text": "live"})
        assert cache.get_exact(cur, scope, question, version) == {"text": "live"}
    with db.scoped(conn, UNRELATED) as cur:
        assert cache.get_exact(cur, UNRELATED, question, version) is None
