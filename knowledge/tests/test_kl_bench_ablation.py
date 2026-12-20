"""Task 8.9: the ablation rows (bench/ablation.py) without a database or a model.

The judge, the summary, the row registry, the cache payload round trip, and the route dispatch are
checked with scripted calls and a fake backend. The rows that query Postgres run in the gate.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ct_knowledge.answer import GraphEvidence, MetricEvidence, ObjectEvidence
from ct_knowledge.auth import Scope
from ct_knowledge.bench import ablation as ab
from ct_knowledge.bench.common import Question
from ct_knowledge.router import Route

DOC_MAP = {"h1": "DOC-000001", "h2": "DOC-000002", "h3": "DOC-000003"}
SCOPE = Scope(username="ct-buyer", principals=frozenset({"buyer"}))


def _question(**overrides: Any) -> Question:
    values: dict[str, Any] = {
        "id": "Q01",
        "text": "Which documents mention vendorID_0457?",
        "kind": "unstructured",
        "expected_docs": ("DOC-000001",),
        "expected_value": None,
        "allowed": frozenset({"ct-buyer"}),
        "denied": frozenset({"ct-nobody"}),
    }
    values.update(overrides)
    return Question(**values)


def _call(question: Question, username: str, outcome: ab.Outcome, ms: float = 1.0) -> ab.Call:
    return ab.Call(question=question, username=username, outcome=outcome, ms=ms)


def test_row_registry_has_one_function_and_one_change_per_row() -> None:
    assert ab.ROW_IDS == ("B0", "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8")
    assert set(ab.ROW_FNS) == set(ab.ROW_IDS)
    assert set(ab.ROW_CHANGES) == set(ab.ROW_IDS)


def test_judge_scores_a_hit_at_its_rank_and_its_coverage() -> None:
    call = _call(_question(), "ct-buyer", ab.Outcome(route="hybrid", hashes=("h2", "h1")))

    result = ab.judge(call, DOC_MAP)

    assert result["eval"] is True
    assert result["hit"] is True
    assert result["rr"] == 0.5
    assert result["coverage"] == 1.0
    assert result["distinct"] == 2
    assert result["short"] is True
    assert result["leak_check"] is False


def test_judge_scores_a_miss_as_zero() -> None:
    call = _call(_question(), "ct-buyer", ab.Outcome(route="hybrid", hashes=("h2", "h3")))

    result = ab.judge(call, DOC_MAP)

    assert result["hit"] is False
    assert result["rr"] == 0.0
    assert result["coverage"] == 0.0


def test_judge_counts_distinct_documents_not_copies() -> None:
    call = _call(_question(), "ct-buyer", ab.Outcome(route="hybrid", hashes=("h1", "h1", "h2")))

    result = ab.judge(call, DOC_MAP)

    assert result["distinct"] == 2
    assert result["rr"] == 1.0


def test_judge_flags_a_leak_for_a_user_who_may_not_read_the_document() -> None:
    call = _call(_question(), "ct-nobody", ab.Outcome(route="hybrid", hashes=("h1",)))

    result = ab.judge(call, DOC_MAP)

    assert result["eval"] is False
    assert result["leak_check"] is True
    assert result["leak"] is True


def test_judge_finds_no_leak_when_the_denied_user_gets_other_documents() -> None:
    call = _call(_question(), "ct-nobody", ab.Outcome(route="hybrid", hashes=("h2",)))

    result = ab.judge(call, DOC_MAP)

    assert result["leak_check"] is True
    assert result["leak"] is False


def test_judge_scores_a_structured_value_to_the_cent() -> None:
    question = _question(
        kind="structured",
        text="What is the total open invoice value in EUR for vendorID_0457?",
        expected_docs=(),
        expected_value=Decimal("47006.00"),
    )
    right = _call(question, "ct-buyer", ab.Outcome(route="sql", value=Decimal("47006.001")))
    wrong = _call(question, "ct-buyer", ab.Outcome(route="hybrid", value=Decimal("1.00")))
    missing = _call(question, "ct-buyer", ab.Outcome(route="hybrid", value=None))
    denied = _call(question, "ct-nobody", ab.Outcome(route="sql", value=Decimal("47006.00")))

    assert ab.judge(right, DOC_MAP)["struct_ok"] is True
    assert ab.judge(wrong, DOC_MAP)["struct_ok"] is False
    assert ab.judge(missing, DOC_MAP)["struct_ok"] is False
    denied_result = ab.judge(denied, DOC_MAP)
    assert denied_result["struct_eval"] is False
    assert denied_result["eval"] is False


def test_summarise_reports_latency_quality_and_structure_for_a_row() -> None:
    hit_q = _question()
    miss_q = _question(id="Q02")
    hit = ab.Outcome(route="hybrid", hashes=("h1",))
    miss = ab.Outcome(route="hybrid", hashes=("h3",))
    quality = [_call(hit_q, "ct-buyer", hit), _call(miss_q, "ct-buyer", miss)]
    latency = [
        _call(hit_q, "ct-buyer", hit, 10.0),
        _call(miss_q, "ct-buyer", miss, 20.0),
        _call(hit_q, "ct-buyer", hit, 30.0),
        _call(miss_q, "ct-buyer", miss, 40.0),
    ]
    ctx = SimpleNamespace(doc_map=DOC_MAP)

    row = ab._summarise("B1", latency, quality, ctx, 7)  # type: ignore[arg-type]

    assert row["status"] == "measured"
    assert row["change"] == ab.ROW_CHANGES["B1"]
    assert row["pairs"] == 4
    assert row["p50_ms"] == 20.0
    assert row["p95_ms"] == 40.0
    assert row["hit_at_10"] == 0.5
    assert row["mrr"] == 0.5
    assert row["eval_pairs"] == 2
    assert row["distinct_docs_top10"] == 1.0
    assert row["short_results"] == 2
    assert row["retrieval_pairs"] == 2
    assert row["leaks"] == 0
    assert row["structured_accuracy"] is None
    assert row["embed_calls"] == 7
    assert row["llm_tokens"] == 0
    assert row["cache"] == {"none": 4}


def test_summarise_of_a_row_with_no_calls_has_no_figures() -> None:
    row = ab._summarise("B0", [], [], SimpleNamespace(doc_map={}), 0)  # type: ignore[arg-type]

    assert row["p50_ms"] is None
    assert row["hit_at_10"] is None
    assert row["structured_accuracy"] is None
    assert row["cache"] == {}


def test_run_one_skips_the_rerank_row_without_a_reranker() -> None:
    row = ab._run_one(SimpleNamespace(), "B5", [], None)  # type: ignore[arg-type]

    assert row["status"] == "skipped"
    assert row["id"] == "B5"
    assert "APPROVE_DOWNLOAD" in row["reason"]


class _FakeEmbedder:
    dim = 3
    model_id = "fake-3"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.0, 0.0, 0.0] for _ in texts]


def test_counting_embedder_counts_calls_not_texts_and_delegates_identity() -> None:
    counting = ab.CountingEmbedder(_FakeEmbedder())

    vectors = counting.embed(["a", "b", "c"])
    counting.embed(["d"])

    assert counting.calls == 2
    assert len(vectors) == 3
    assert counting.dim == 3
    assert counting.model_id == "fake-3"


def test_literal_writes_a_pgvector_text_value() -> None:
    assert ab._literal([0.5, 1.0, -2.0]) == "[0.5,1.0,-2.0]"


def test_collapse_rows_keeps_the_first_row_per_near_group() -> None:
    rows = [
        ("h1", "g1", ["group:legal"], "a"),
        ("h2", "g1", ["group:legal"], "b"),
        ("h3", None, ["group:legal"], "c"),
        ("h3", None, ["group:legal"], "d"),
    ]

    kept = ab._collapse_rows(rows)

    assert [row[0] for row in kept] == ["h1", "h3"]


def test_passages_of_a_structured_question_carry_the_naive_total() -> None:
    question = _question(
        kind="structured",
        text="What is the total open invoice value in EUR for vendorID_0457?",
        expected_docs=(),
        expected_value=Decimal("15.00"),
    )

    outcome = ab._passages(question, [("h1", "vendor_0457 EUR 10"), ("h2", "vendor_0457 EUR 5")])

    assert outcome.route == "hybrid"
    assert outcome.hashes == ("h1", "h2")
    assert outcome.value == Decimal("15.00")


def test_passages_of_an_unstructured_question_have_no_value() -> None:
    outcome = ab._passages(_question(), [("h1", "EUR 10")])

    assert outcome.value is None


def test_stored_answer_round_trips_through_the_cache_payload() -> None:
    outcome = ab.Outcome(route="sql", hashes=("h1", "h2"), value=Decimal("12.50"))

    stored = ab._stored(outcome)
    back = ab._from_stored(stored, "exact")

    assert stored["citations"] == [
        {"type": "passage", "content_hash": "h1"},
        {"type": "passage", "content_hash": "h2"},
    ]
    assert back == ab.Outcome(
        route="sql", hashes=("h1", "h2"), value=Decimal("12.50"), cached="exact"
    )


def test_stored_answer_without_a_value_keeps_none() -> None:
    back = ab._from_stored(ab._stored(ab.Outcome(route="hybrid", hashes=())), "semantic")

    assert back.value is None
    assert back.cached == "semantic"


def test_entity_pairs_follow_the_kind_order() -> None:
    pairs = ab._entity_pairs(
        {"document": ["D1"], "invoice": ["INV1"], "supplier": ["S1"], "purchase_order": []}
    )

    assert pairs == [("supplier", "S1"), ("invoice", "INV1"), ("document", "D1")]


def test_reranker_is_present_only_when_its_folder_is_in_the_model_dir(tmp_path: Path) -> None:
    values = {"KL_MODEL_DIR": str(tmp_path)}
    assert ab.reranker_present(values) is False

    (tmp_path / "models--Xenova--ms-marco-MiniLM-L-6-v2").mkdir()
    assert ab.reranker_present(values) is True


class _FakeBackend:
    def __init__(self, *, found: bool = False) -> None:
        self.lookups: list[tuple[str, str]] = []
        self.found = found

    def metric(self, scope: Any, name: str, params: dict[str, Any]) -> MetricEvidence:
        return MetricEvidence(
            name=name,
            view=f"kl.v_metric_{name}",
            rows=(
                {"open_invoice_value_eur": Decimal("10.00")},
                {"open_invoice_value_eur": Decimal("5.50")},
            ),
            value_column="open_invoice_value_eur",
        )

    def lookup(self, scope: Any, kind: str, key: str) -> ObjectEvidence:
        self.lookups.append((kind, key))
        if not self.found:
            return ObjectEvidence(kind=kind, key=key, found=False, fields={})
        if kind == "document":
            return ObjectEvidence(kind=kind, key=key, found=True, fields={"content_hash": "h2"})
        return ObjectEvidence(kind=kind, key=key, found=True, fields={"id": key})

    def neighbours(self, scope: Any, kind: str, key: str, depth: int) -> GraphEvidence:
        return GraphEvidence(
            kind=kind,
            key=key,
            neighbours=(
                {"type": "document", "key": "h1"},
                {"type": "supplier", "key": "S2"},
            ),
        )


def _ctx(backend: _FakeBackend) -> Any:
    return SimpleNamespace(backend=backend, embed=lambda text: [0.0, 0.0, 0.0])


def test_gather_answers_a_metric_route_with_its_summed_value() -> None:
    route = Route(
        kind="sql",
        params={"metric": "open_invoice_value", "params": {"supplier_code": "vendorID_0457"}},
    )

    outcome = ab._gather(_ctx(_FakeBackend()), SCOPE, route, "q", None, "hnsw")

    assert outcome == ab.Outcome(route="sql", value=Decimal("15.50"))


def test_gather_lookup_route_returns_the_documents_linked_to_each_found_record() -> None:
    backend = _FakeBackend(found=True)
    route = Route(kind="lookup", params={"entities": {"supplier": ["vendorID_0457"]}})

    outcome = ab._gather(_ctx(backend), SCOPE, route, "q", None, "hnsw")

    # The lookup is not discarded: the record's linked documents are the route's evidence, so a
    # lookup question with expected documents can be hit or missed like any other row.
    assert outcome == ab.Outcome(route="lookup", hashes=("h1",))
    assert backend.lookups == [("supplier", "vendorID_0457")]


def test_gather_lookup_of_a_document_id_returns_that_document() -> None:
    backend = _FakeBackend(found=True)
    route = Route(kind="lookup", params={"entities": {"document": ["h2"]}})

    outcome = ab._gather(_ctx(backend), SCOPE, route, "q", None, "hnsw")

    assert outcome == ab.Outcome(route="lookup", hashes=("h2",))


def test_gather_lookup_of_a_missing_record_returns_no_documents() -> None:
    backend = _FakeBackend(found=False)
    route = Route(kind="lookup", params={"entities": {"supplier": ["vendorID_0457"]}})

    outcome = ab._gather(_ctx(backend), SCOPE, route, "q", None, "hnsw")

    assert outcome == ab.Outcome(route="lookup")
    assert backend.lookups == [("supplier", "vendorID_0457")]


def test_gather_graph_route_returns_the_linked_documents_only() -> None:
    route = Route(kind="graph", params={"entities": {"supplier": ["vendorID_0457"]}})

    outcome = ab._gather(_ctx(_FakeBackend()), SCOPE, route, "q", None, "hnsw")

    assert outcome == ab.Outcome(route="graph", hashes=("h1",))


def test_gather_graph_route_without_an_entity_is_empty() -> None:
    route = Route(kind="graph", params={"entities": {}})

    outcome = ab._gather(_ctx(_FakeBackend()), SCOPE, route, "q", None, "hnsw")

    assert outcome == ab.Outcome(route="graph")


def test_gather_composite_merges_its_parts() -> None:
    route = Route(
        kind="composite",
        parts=[
            Route(
                kind="sql",
                params={
                    "metric": "open_invoice_value",
                    "params": {"supplier_code": "vendorID_0457"},
                },
            ),
            Route(kind="graph", params={"entities": {"supplier": ["vendorID_0457"]}}),
        ],
    )

    outcome = ab._gather(_ctx(_FakeBackend()), SCOPE, route, "q", None, "hnsw")

    assert outcome.route == "composite"
    assert outcome.value == Decimal("15.50")
    assert outcome.hashes == ("h1",)
