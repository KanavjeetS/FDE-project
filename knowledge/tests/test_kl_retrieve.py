"""Task 8.7: scoped session, BM25, vector, RRF, rerank, hybrid, graph and caches (offline, fakes).

The SQL is checked for the things that matter (the role, the principals, the index settings, the
scope hash, the fixed statement shapes). Row filtering by principal is RLS in Postgres and is proven
against the live database in test_kl_live.py (CT_KL_SCRATCH=1).
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Sequence
from typing import Any

import pytest

from ct_knowledge import cache, db, graph
from ct_knowledge.auth import Scope
from ct_knowledge.retrieve import bm25, fuse, hybrid, rerank, vector
from ct_knowledge.retrieve.hits import Hit

SCOPE = Scope(
    username="ct-buyer", principals=frozenset({"user:ct-buyer", "role:buyer", "group:procurement"})
)
VECTOR = [0.1] * 384


class Cur:
    """A cursor that answers each query with the rows of the first needle it contains."""

    def __init__(self, answers: Sequence[tuple[str, Sequence[tuple[Any, ...]]]]) -> None:
        self.rowcount = 1
        self.answers = list(answers)
        self.log: list[tuple[str, Any]] = []
        self.rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> Cur:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        text = " ".join(sql.split())
        self.log.append((text, params))
        self.rows = []
        for needle, rows in self.answers:
            if needle in sql:
                self.rows = list(rows)
                return

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def statements(self) -> list[str]:
        return [statement for statement, _ in self.log]


class Conn:
    def __init__(self, cur: Cur) -> None:
        self._cur = cur
        self.commits = 0

    def cursor(self) -> Cur:
        return self._cur

    def transaction(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    def commit(self) -> None:
        self.commits += 1


def _hit(
    chunk_id: int, *, group: str | None = None, digest: str | None = None, score: float = 1.0
) -> Hit:
    return Hit(
        chunk_id=chunk_id,
        content_hash=digest or f"{chunk_id:064x}",
        near_group_id=group,
        source_uri=f"docs/{chunk_id}.md",
        text=f"passage {chunk_id}",
        score=score,
        stage_scores={},
    )


def _row(hit: Hit) -> tuple[Any, ...]:
    return (hit.chunk_id, hit.content_hash, hit.near_group_id, hit.source_uri, hit.text, hit.score)


# Session -------------------------------------------------------------------------------------


def test_scope_hash_is_the_sha256_of_the_sorted_principals() -> None:
    expected = hashlib.sha256(",".join(sorted(SCOPE.principals)).encode("utf-8")).hexdigest()
    assert SCOPE.hash() == expected


def test_scoped_runs_as_the_reader_with_the_principals_and_index_settings() -> None:
    cur = Cur([])
    with db.scoped(Conn(cur), SCOPE) as yielded:
        assert yielded is cur
    statements = cur.statements()
    assert statements[0] == "SET LOCAL ROLE ct_kl_reader"
    principal_call = next(p for s, p in cur.log if "ct.principals" in s)
    assert principal_call == (
        "group:procurement,role:buyer,user:ct-buyer",
        "40",
        "relaxed_order",
        "20000",
    )
    joined = " ".join(statements)
    assert "hnsw.iterative_scan" in joined and "hnsw.ef_search" in joined
    assert "hnsw.max_scan_tuples" in joined
    assert len(statements) == 2


def test_scoped_refuses_an_empty_scope_before_any_statement() -> None:
    cur = Cur([])
    nobody = Scope(username="ct-nobody", principals=frozenset())
    with pytest.raises(ValueError), db.scoped(Conn(cur), nobody):
        pass
    assert cur.log == []


def test_scoped_accepts_custom_search_settings() -> None:
    cur = Cur([])
    with db.scoped(Conn(cur), SCOPE, ef_search=80, max_scan_tuples=5000):
        pass
    values = [p for s, p in cur.log if "hnsw" in s and p]
    assert values == [("group:procurement,role:buyer,user:ct-buyer", "80", "relaxed_order", "5000")]


# BM25 and vector -----------------------------------------------------------------------------


def test_bm25_uses_full_text_ranking_and_maps_rows_to_hits() -> None:
    hit = _hit(1, score=0.5)
    cur = Cur([("ts_rank_cd", [_row(hit)])])
    found = bm25.search(cur, "invoice on hold", limit=7)
    sql, params = cur.log[0]
    assert "ts_rank_cd" in sql and "websearch_to_tsquery" in sql and "kl.current_principals" in sql
    assert params == ("invoice on hold", 7)
    assert found == [Hit(1, hit.content_hash, None, hit.source_uri, hit.text, 0.5, {"bm25": 0.5})]


def test_vector_hnsw_is_the_default_and_uses_cosine_distance() -> None:
    hit = _hit(2, score=0.9)
    cur = Cur([("<=>", [_row(hit)])])
    found = vector.search(cur, VECTOR, limit=5)
    statements = cur.statements()
    assert not any("enable_indexscan" in s for s in statements)
    assert "<=>" in statements[-1] and "ORDER BY" in statements[-1]
    assert found[0].stage_scores == {"vector": 0.9}


def test_vector_exact_turns_the_index_off_for_the_statement() -> None:
    cur = Cur([("<=>", [])])
    vector.search(cur, VECTOR, limit=5, mode="exact")
    assert any("SET LOCAL enable_indexscan = off" in s for s in cur.statements())


def test_vector_halfvec_compares_in_half_precision() -> None:
    cur = Cur([("halfvec", [])])
    vector.search(cur, VECTOR, limit=5, mode="halfvec")
    assert "halfvec(384)" in cur.statements()[-1]


def test_vector_rejects_an_unknown_mode_and_a_wrong_width() -> None:
    with pytest.raises(ValueError):
        vector.search(Cur([]), VECTOR, mode="ivf")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        vector.search(Cur([]), [0.1, 0.2])


# Fuse ----------------------------------------------------------------------------------------


def test_rrf_ranks_a_hit_found_by_both_methods_first() -> None:
    a, b, c = _hit(1), _hit(2), _hit(3)
    fused = fuse.rrf([[a, b], [b, c]], limit=10)
    assert [h.chunk_id for h in fused] == [2, 1, 3]
    assert set(fused[0].stage_scores) == {"rrf"}
    assert fused[0].score > fused[1].score


def test_rrf_respects_the_limit_and_is_deterministic_on_ties() -> None:
    hits = [_hit(i) for i in range(1, 6)]
    first = fuse.rrf([hits], limit=3)
    assert [h.chunk_id for h in first] == [1, 2, 3]
    assert [h.chunk_id for h in fuse.rrf([hits], limit=3)] == [1, 2, 3]


def test_collapse_keeps_the_best_copy_of_each_near_group_and_each_document() -> None:
    hits = [
        _hit(1, group="g1"),
        _hit(2, group="g1"),
        _hit(3, digest="d" * 64),
        _hit(4, digest="d" * 64),
        _hit(5),
    ]
    assert [h.chunk_id for h in fuse.collapse(hits)] == [1, 3, 5]


# Rerank --------------------------------------------------------------------------------------


class _Reranker:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores
        self.seen: list[str] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.seen = list(passages)
        return self.scores[: len(passages)]


def test_rerank_reorders_the_head_and_keeps_the_tail() -> None:
    hits = [_hit(1), _hit(2), _hit(3), _hit(4)]
    reranker = _Reranker([0.1, 0.9, 0.5])
    result = rerank.rerank("q", hits, reranker, top=3)
    assert [h.chunk_id for h in result] == [2, 3, 1, 4]
    assert result[0].stage_scores["rerank"] == 0.9
    assert reranker.seen == ["passage 1", "passage 2", "passage 3"]


def test_rerank_of_nothing_is_nothing() -> None:
    assert rerank.rerank("q", [], _Reranker([])) == []


def test_fast_reranker_loads_the_model_once(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Model:
        def rerank(self, query: str, documents: list[str]) -> list[float]:
            return [float(len(d)) for d in documents]

    loads: list[int] = []

    def fake_create(path: Any, threads: int) -> _Model:
        loads.append(threads)
        return _Model()

    monkeypatch.setattr(rerank, "_create_reranker", fake_create)
    model = rerank.FastReranker(db.REPO_ROOT / "data/work/models/hf")
    assert model.score("q", ["ab", "abcd"]) == [2.0, 4.0]
    assert model.score("q", ["x"]) == [1.0]
    assert loads == [rerank.THREADS]


# Hybrid --------------------------------------------------------------------------------------


def test_hybrid_fuses_both_methods_collapses_and_returns_k() -> None:
    lexical = [_hit(1), _hit(2, group="g")]
    semantic = [_hit(2, group="g"), _hit(3), _hit(4)]
    cur = Cur(
        [
            ("ts_rank_cd", [_row(h) for h in lexical]),
            ("<=>", [_row(h) for h in semantic]),
        ]
    )
    found = hybrid.search(cur, "question", VECTOR, k=2)
    assert len(found) == 2
    assert found[0].chunk_id == 2
    assert {h.chunk_id for h in found} <= {1, 2, 3, 4}


def test_hybrid_reranks_when_a_reranker_is_given() -> None:
    cur = Cur([("ts_rank_cd", [_row(_hit(1)), _row(_hit(2))]), ("<=>", [_row(_hit(2))])])
    found = hybrid.search(cur, "q", VECTOR, k=2, reranker=_Reranker([0.8, 0.2]))
    assert found[0].chunk_id == 2 and "rerank" in found[0].stage_scores


# Graph ---------------------------------------------------------------------------------------


def test_graph_walks_one_hop_and_lists_linked_documents() -> None:
    cur = Cur(
        [
            (
                "WITH RECURSIVE",
                [
                    ("supplier:sup.bpi.vendorID_1", 0),
                    ("invoice:inv.1", 1),
                    ("purchase_order:po.1", 1),
                ],
            ),
            (
                "FROM kl.v_ont_edge",
                [
                    ("invoice", "inv.1", "supplier", "sup.bpi.vendorID_1"),
                    ("purchase_order", "po.1", "supplier", "sup.bpi.vendorID_1"),
                ],
            ),
            ("FROM kl.v_doc_link", [("d" * 64,)]),
        ]
    )
    result = graph.traverse(cur, "supplier", "sup.bpi.vendorID_1", depth=1)
    assert ("supplier", "sup.bpi.vendorID_1") in result.nodes
    assert ("invoice", "inv.1") in result.nodes
    assert len(result.edges) == 2
    assert result.documents == ("d" * 64,)
    assert "WITH RECURSIVE" in cur.statements()[0]


@pytest.mark.parametrize("object_type,depth", [("vendor", 1), ("supplier", 0), ("supplier", 3)])
def test_graph_refuses_a_bad_type_or_depth(object_type: str, depth: int) -> None:
    with pytest.raises(ValueError):
        graph.traverse(Cur([]), object_type, "x", depth=depth)


def test_graph_with_no_edges_returns_the_start_node_only() -> None:
    cur = Cur([("WITH RECURSIVE", [("supplier:sup.x", 0)])])
    result = graph.traverse(cur, "supplier", "sup.x", depth=2)
    assert result.nodes == (("supplier", "sup.x"),)
    assert result.edges == () and result.documents == ()


# Cache ---------------------------------------------------------------------------------------


def test_normalise_lowers_collapses_and_drops_final_punctuation() -> None:
    assert cache.normalise("  What IS the   total?! ") == "what is the total"


def test_has_entity_is_true_for_ids_and_numbers_only() -> None:
    assert cache.has_entity("invoices on hold for sup.bpi.vendorID_0042")
    assert cache.has_entity("on hold for V0042") and cache.has_entity("EUR 500")
    assert not cache.has_entity("what are the payment terms")


def test_data_version_reads_the_single_row() -> None:
    assert cache.data_version(Cur([("kl.data_version", [(12,)])])) == 12
    assert cache.data_version(Cur([])) == 0


def test_get_exact_is_keyed_by_scope_version_and_case_preserving_question() -> None:
    answer = {"text": "Net 30", "citations": []}
    cur = Cur([("answer_cache", [(answer,)])])
    assert cache.get_exact(cur, SCOPE, "Net  30 days?", 4) == answer
    _, params = cur.log[0]
    assert params == (SCOPE.hash(), 4, "KL2:Net 30 days?")


def test_get_exact_misses_when_there_is_no_row() -> None:
    assert cache.get_exact(Cur([]), SCOPE, "anything", 1) is None


def test_put_inserts_once_with_the_scope_hash_and_the_vector() -> None:
    cur = Cur([])
    cache.put(cur, SCOPE, "What are the payment terms?", 2, {"text": "a"}, vector=VECTOR)
    sql, params = cur.log[-1]
    assert "ON CONFLICT (scope_hash, data_version, question_norm) DO NOTHING" in sql
    assert "FROM kl.data_version WHERE id = 1 AND version = %s" in sql
    assert params[-1] == 2
    assert params[0] == SCOPE.hash() and params[1] == 2
    assert params[2] == "KL2:What are the payment terms?"
    assert params[3].startswith("[") and params[4] == '{"text": "a"}'
    assert params[5] is False


def test_put_without_a_vector_stores_null_and_flags_entities() -> None:
    cur = Cur([])
    cache.put(cur, SCOPE, "invoice sup.x", 2, {"text": "b"})
    _, params = cur.log[-1]
    assert params[3] is None and params[5] is True


def test_get_semantic_returns_a_close_answer_and_misses_a_far_one() -> None:
    near = {"text": "close"}
    assert cache.get_semantic(Cur([("question_vec", [(near, 0.97)])]), SCOPE, VECTOR, 3) == near
    far = Cur([("question_vec", [({"text": "far"}, 0.5)])])
    assert cache.get_semantic(far, SCOPE, VECTOR, 3) is None
    assert cache.get_semantic(Cur([]), SCOPE, VECTOR, 3) is None


def test_get_semantic_only_considers_questions_without_entities() -> None:
    cur = Cur([("question_vec", [])])
    cache.get_semantic(cur, SCOPE, VECTOR, 3)
    assert "NOT has_entity" in cur.statements()[-1]


def test_current_cache_read_captures_generation_even_on_miss() -> None:
    cur = Cur([("LEFT JOIN kl.answer_cache", [(17, None)])])
    assert cache.get_current(cur, SCOPE, "Which invoices?") == (17, None)
    assert len(cur.log) == 1 and cur.log[0][1] == (SCOPE.hash(), "KL2:Which invoices?")


def test_current_cache_read_captures_hit_and_rejects_missing_metadata() -> None:
    stored = {"text": "answer"}
    assert cache.get_current(Cur([("LEFT JOIN", [(19, stored)])]), SCOPE, "q") == (19, stored)
    with pytest.raises(RuntimeError, match="generation is missing"):
        cache.get_current(Cur([]), SCOPE, "q")


@pytest.mark.parametrize("current", [[], [(4,)], [(3,)]])
def test_duplicate_writer_is_benign_only_if_generation_survives(current: list[Any]) -> None:
    cur = Cur([("SELECT version FROM kl.data_version", current)])
    cur.rowcount = 0
    if current == [(3,)]:
        cache.put(cur, SCOPE, "q", 3, {"text": "answer"})
    else:
        with pytest.raises(RuntimeError, match="data changed"):
            cache.put(cur, SCOPE, "q", 3, {"text": "answer"})


def test_new_semantic_candidates_cannot_reuse_old_router_answers() -> None:
    cur = Cur([])
    cache.get_semantic(cur, SCOPE, VECTOR, 3)
    sql, params = cur.log[0]
    assert "starts_with(question_norm, %s)" in sql
    assert params[3] == cache.KEY_PREFIX
    assert cache.normalise("KL2:question") != cache.KEY_PREFIX + "question"


def test_exact_keys_keep_case_sensitive_identifiers_and_qualifiers_distinct() -> None:
    questions = ["lookup sup.Acme.ID", "lookup sup.Acme.id", "lookup sup.Acme.ID?"]
    cur = Cur([("LEFT JOIN", [(1, None)])])
    for q in questions:
        cache.get_current(cur, SCOPE, q)
    assert len({params[1] for _, params in cur.log}) == len(questions)
