"""Task 8.8: the database backend the server reads through (PHASE_8_PLAN D5, D8, D9, D13).

Offline: scoped() and the 8.7 retrieval functions are replaced, so the tests check the statements,
the scope each read runs under, and the mapping of rows. The live reads are in tests/gate8.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_knowledge import backend as backend_mod
from ct_knowledge import metrics
from ct_knowledge.answer import Answer, MetricEvidence
from ct_knowledge.auth import Scope
from ct_knowledge.backend import (
    DbAnswerCache,
    DbBackend,
    answer_from_dict,
    model_dir,
    open_backend,
)
from ct_knowledge.ingest.embed import HashEmbedder
from ct_knowledge.retrieve.hits import Hit
from ct_knowledge.retrieve.rerank import FastReranker

REPO = Path(__file__).resolve().parents[2]
BUYER = Scope("ct-buyer", frozenset({"user:ct-buyer", "role:buyer", "group:procurement"}))
CATALOG = metrics.load_catalog()


class Column:
    def __init__(self, name: str) -> None:
        self.name = name


class FakeCursor:
    def __init__(
        self, rows: list[tuple[Any, ...]] | None = None, names: tuple[str, ...] = ()
    ) -> None:
        self.rows = rows or []
        self.description = [Column(name) for name in names]
        self.executed: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self.rows)


class FakeConnection:
    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class Recorder:
    """Records each scoped() call: which scope it ran under, and which cursor it handed out."""

    def __init__(self, cursor: FakeCursor) -> None:
        self.cursor = cursor
        self.scopes: list[Scope] = []


@pytest.fixture
def run_as(monkeypatch: pytest.MonkeyPatch) -> Any:
    def install(cursor: FakeCursor) -> Recorder:
        recorder = Recorder(cursor)

        @contextmanager
        def fake_scoped(conn: Any, scope: Scope, **kwargs: Any) -> Iterator[FakeCursor]:
            recorder.scopes.append(scope)
            yield cursor

        monkeypatch.setattr(backend_mod, "scoped", fake_scoped)
        return recorder

    return install


def make_backend(embedder: Any = None, reranker: Any = None) -> DbBackend:
    return DbBackend(
        FakeConnection,
        embedder=embedder or HashEmbedder(),
        catalog=CATALOG,
        reranker=reranker,
    )


def test_lookup_maps_the_row_to_named_fields_under_the_callers_scope(run_as: Any) -> None:
    cursor = FakeCursor(
        rows=[("sup.bpi.vendorID_0042", "Acme Parts", "vendorID_0042", False, 4)],
        names=("id", "name", "vendor_code", "blocked_for_invoices", "rating"),
    )
    recorder = run_as(cursor)
    found = make_backend().lookup(BUYER, "supplier", "vendorID_0042")
    assert found.found is True
    assert found.fields == {
        "id": "sup.bpi.vendorID_0042",
        "name": "Acme Parts",
        "vendor_code": "vendorID_0042",
        "blocked_for_invoices": False,
        "rating": 4,
    }
    assert recorder.scopes == [BUYER]
    sql, params = cursor.executed[0]
    assert "FROM kl.v_supplier" in sql
    assert params == {"key": "vendorID_0042"}


def test_lookup_with_no_row_is_not_found_with_no_fields(run_as: Any) -> None:
    run_as(FakeCursor(rows=[], names=("id",)))
    found = make_backend().lookup(BUYER, "invoice", "INV-404")
    assert found.found is False
    assert found.fields == {}


def test_document_lookup_reads_the_document_table_not_an_ontology_view(run_as: Any) -> None:
    cursor = FakeCursor(rows=[], names=())
    run_as(cursor)
    make_backend().lookup(BUYER, "document", "DOC-000001")
    assert "FROM kl.document" in cursor.executed[0][0]


def test_metric_runs_the_catalogue_sql_and_names_its_view_and_value_column(run_as: Any) -> None:
    cursor = FakeCursor(
        rows=[("sup.bpi.vendorID_0042", "vendorID_0042", 2, Decimal("1200.50"), Decimal("0"))],
        names=(
            "supplier_id",
            "vendor_code",
            "invoice_count",
            "total_amount_eur",
            "total_outstanding_eur",
        ),
    )
    run_as(cursor)
    evidence = make_backend().metric(BUYER, "invoices_on_hold", {"supplier_code": "vendorID_0042"})
    assert isinstance(evidence, MetricEvidence)
    assert evidence.view == "kl.v_metric_invoices_on_hold"
    assert evidence.value_column == "total_amount_eur"
    assert evidence.rows[0]["invoice_count"] == 2
    sql, params = cursor.executed[0]
    assert "kl.v_metric_invoices_on_hold" in sql
    assert params == {"supplier_code": "vendorID_0042"}


def test_an_unknown_metric_is_refused_before_any_statement_runs(run_as: Any) -> None:
    cursor = FakeCursor()
    run_as(cursor)
    with pytest.raises(metrics.MetricError):
        make_backend().metric(BUYER, "drop_everything", {})
    assert cursor.executed == []


def test_search_fuses_the_hits_and_attaches_each_chunk_ordinal(
    run_as: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    hits = [
        Hit(
            chunk_id=11,
            content_hash="a" * 64,
            near_group_id=None,
            source_uri="s3/x.md",
            text="one",
            score=0.9,
            stage_scores={},
        ),
        Hit(
            chunk_id=12,
            content_hash="b" * 64,
            near_group_id=None,
            source_uri="s3/y.md",
            text="two",
            score=0.5,
            stage_scores={},
        ),
    ]
    seen: dict[str, Any] = {}

    def fake_hybrid(
        cur: Any, question: str, vec: Any, *, k: int, reranker: Any, **kw: Any
    ) -> list[Hit]:
        seen.update(question=question, k=k, reranker=reranker, dim=len(vec))
        return hits

    monkeypatch.setattr(backend_mod.hybrid, "search", fake_hybrid)
    cursor = FakeCursor(rows=[(11, 0), (12, 3)], names=("chunk_id", "ord"))
    run_as(cursor)
    passages = make_backend().search(BUYER, "hold policy", 5)
    assert seen == {"question": "hold policy", "k": 5, "reranker": None, "dim": 384}
    assert [(p.text, p.ordinal, p.source_uri) for p in passages] == [
        ("one", 0, "s3/x.md"),
        ("two", 3, "s3/y.md"),
    ]
    assert passages[0].score == pytest.approx(0.9)
    assert "FROM kl.chunk" in cursor.executed[0][0]


def test_search_with_no_hits_skips_the_ordinal_query(
    run_as: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backend_mod.hybrid, "search", lambda *a, **k: [])
    cursor = FakeCursor()
    run_as(cursor)
    assert make_backend().search(BUYER, "nothing here", 5) == []
    assert cursor.executed == []


def test_neighbours_drops_the_start_node_and_lists_documents(
    run_as: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ct_knowledge.graph import Graph

    graph = Graph(
        nodes=(("supplier", "sup.bpi.vendorID_0042"), ("invoice", "INV-1001")),
        edges=(("invoice", "INV-1001", "supplier", "sup.bpi.vendorID_0042"),),
        documents=("c" * 64,),
    )
    monkeypatch.setattr(backend_mod.graph, "traverse", lambda cur, kind, key, depth: graph)
    run_as(FakeCursor())
    evidence = make_backend().neighbours(BUYER, "supplier", "sup.bpi.vendorID_0042", 2)
    assert evidence.neighbours == (
        {"type": "invoice", "key": "INV-1001"},
        {"type": "document", "key": "c" * 64},
    )


def test_neighbours_refuses_a_document_start_node(run_as: Any) -> None:
    run_as(FakeCursor())
    with pytest.raises(ValueError, match="supplier, purchase_order or invoice"):
        make_backend().neighbours(BUYER, "document", "DOC-000001", 1)


def test_sources_reads_the_document_count_view(run_as: Any) -> None:
    cursor = FakeCursor(rows=[("s3", 4), ("sharepoint", 2)], names=())
    run_as(cursor)
    assert make_backend().sources(BUYER) == [
        {"source_system": "s3", "document_count": 4},
        {"source_system": "sharepoint", "document_count": 2},
    ]
    assert "kl.v_metric_documents_by_source" in cursor.executed[0][0]


def test_the_answer_cache_hits_on_the_same_scope_and_version(
    run_as: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = {
        "route": "sql",
        "text": "invoices_on_hold: total 1200.50 EUR",
        "citations": [{"type": "metric", "metric": "invoices_on_hold"}],
        "value": "1200.50",
        "timings_ms": {"route": 0.1},
        "cached": "none",
    }
    monkeypatch.setattr(backend_mod.cache_store, "data_version", lambda cur: 7)
    seen: dict[str, Any] = {}

    def fake_get(cur: Any, scope: Scope, question: str, version: int) -> dict[str, Any]:
        seen.update(scope=scope, question=question, version=version)
        return stored

    monkeypatch.setattr(backend_mod.cache_store, "get_exact", fake_get)
    run_as(FakeCursor())
    hit = DbAnswerCache(FakeConnection).get(BUYER, "What is the total?")
    assert seen == {"scope": BUYER, "question": "What is the total?", "version": 7}
    assert isinstance(hit, Answer)
    assert hit.value == Decimal("1200.50")
    assert hit.text == stored["text"]


def test_the_answer_cache_misses_cleanly(run_as: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod.cache_store, "data_version", lambda cur: 1)
    monkeypatch.setattr(backend_mod.cache_store, "get_exact", lambda *a: None)
    run_as(FakeCursor())
    assert DbAnswerCache(FakeConnection).get(BUYER, "unseen") is None


def test_the_answer_cache_stores_the_answer_under_the_current_version(
    run_as: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backend_mod.cache_store, "data_version", lambda cur: 3)
    written: dict[str, Any] = {}

    def fake_put(
        cur: Any, scope: Scope, question: str, version: int, answer: dict[str, Any]
    ) -> None:
        written.update(scope=scope, question=question, version=version, answer=answer)

    monkeypatch.setattr(backend_mod.cache_store, "put", fake_put)
    run_as(FakeCursor())
    answer = Answer("hybrid", "text", (), None, {"route": 0.1})
    DbAnswerCache(FakeConnection).put(BUYER, "q", answer)
    assert written["version"] == 3
    assert written["answer"]["text"] == "text"


def test_answer_from_dict_restores_the_value_and_timings() -> None:
    restored = answer_from_dict(
        {
            "route": "sql",
            "text": "t",
            "citations": [{"a": 1}],
            "value": "0.00",
            "timings_ms": {"x": 1},
        }
    )
    assert restored.value == Decimal("0.00")
    assert restored.citations == ({"a": 1},)
    assert restored.timings_ms == {"x": 1.0}
    assert answer_from_dict({"route": "hybrid", "text": "t", "value": None}).value is None


def test_model_dir_is_relative_to_the_repo_unless_absolute(tmp_path: Path) -> None:
    assert model_dir({}) == REPO / "data/work/models/hf"
    assert model_dir({"KL_MODEL_DIR": "custom/models"}) == REPO / "custom/models"
    assert model_dir({"KL_MODEL_DIR": str(tmp_path)}) == tmp_path


def test_open_backend_keeps_the_reranker_off_unless_asked(tmp_path: Path) -> None:
    off = open_backend({"KL_MODEL_DIR": str(tmp_path), "KL_RERANK": "0"}, embedder=HashEmbedder())
    assert off._reranker is None
    on = open_backend({"KL_MODEL_DIR": str(tmp_path), "KL_RERANK": "1"}, embedder=HashEmbedder())
    assert isinstance(on._reranker, FastReranker)
