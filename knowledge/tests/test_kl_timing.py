"""G8.4: per-stage timings for one request (ct_knowledge/timing.py and the stages the service and
backend record). Offline: the backend reads are replaced by fakes, so no database or model runs.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pytest

from ct_knowledge import backend as backend_mod
from ct_knowledge import metrics, timing
from ct_knowledge.answer import Answer, GraphEvidence, MetricEvidence, ObjectEvidence
from ct_knowledge.auth import Scope
from ct_knowledge.mcp_server import KnowledgeService
from ct_knowledge.retrieve import hybrid


def test_a_stage_inside_a_recording_is_timed_by_name() -> None:
    with timing.recording() as stages, timing.stage("embed"):
        pass

    assert set(stages) == {"embed"}
    assert stages["embed"] >= 0.0


def test_a_repeated_stage_is_summed_into_one_figure() -> None:
    with timing.recording() as stages:
        for _ in range(3):
            with timing.stage("lookup"):
                pass

    assert list(stages) == ["lookup"]


def test_a_stage_outside_any_recording_is_a_no_op() -> None:
    with timing.stage("orphan"):
        value = 7

    assert value == 7


def test_an_inner_recording_does_not_leak_into_the_outer_one() -> None:
    with timing.recording() as outer:
        with timing.stage("route"):
            pass
        with timing.recording() as inner, timing.stage("embed"):
            pass

    assert set(outer) == {"route"}
    assert set(inner) == {"embed"}


def test_server_timing_header_round_trips_its_stages() -> None:
    header = timing.format_server_timing({"token_check": 1.5, "route": 0.25})

    assert header == "token_check;dur=1.5, route;dur=0.25"
    assert timing.parse_server_timing(header) == {"token_check": 1.5, "route": 0.25}


def test_server_timing_parse_ignores_an_absent_or_malformed_header() -> None:
    assert timing.parse_server_timing(None) == {}
    assert timing.parse_server_timing("garbage, x;dur=notanumber") == {}


class _FakeCursor:
    description = None

    def execute(self, sql: str, params: Any = None) -> None:
        self.sql = sql

    def fetchone(self) -> None:
        return None

    def fetchall(self) -> list[Any]:
        return []


@contextmanager
def _fake_reader(connect: Any, scope: Any, **kwargs: Any) -> Iterator[_FakeCursor]:
    yield _FakeCursor()


class _Embedder:
    dim = 3
    model_id = "fake"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.0, 0.0, 1.0] for _ in texts]


def _scope() -> Scope:
    return Scope(username="ct-buyer", principals=frozenset({"buyer"}))


def test_the_backend_search_records_the_query_embedding_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backend_mod, "_reader", _fake_reader)
    monkeypatch.setattr(hybrid, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(backend_mod, "_ordinals", lambda cur, ids: {})
    backend = backend_mod.DbBackend(lambda: None, embedder=_Embedder(), catalog={}, reranker=None)

    with timing.recording() as stages:
        backend.search(_scope(), "which documents", 5)

    assert "embed" in stages
    assert "sql" in stages


def test_the_backend_lookup_and_metric_record_their_stages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "_reader", _fake_reader)
    monkeypatch.setattr(metrics, "build", lambda name, params, catalog: ("SELECT 1", {}))
    backend = backend_mod.DbBackend(lambda: None, embedder=_Embedder(), catalog={})

    with timing.recording() as stages:
        backend.lookup(_scope(), "supplier", "vendorID_0457")
        backend.metric(_scope(), "open_invoice_value", {})

    assert "lookup" in stages
    assert "sql" in stages


class _Backend:
    def search(self, scope: Any, query: str, k: int) -> list[Any]:
        return []

    def metric(self, scope: Any, name: str, params: Any) -> MetricEvidence:
        return MetricEvidence(name=name, view="v", rows=(), value_column="value")

    def lookup(self, scope: Any, kind: str, key: str) -> ObjectEvidence:
        return ObjectEvidence(kind=kind, key=key, found=False, fields={})

    def neighbours(self, scope: Any, kind: str, key: str, depth: int) -> GraphEvidence:
        return GraphEvidence(kind=kind, key=key, neighbours=())

    def sources(self, scope: Any) -> list[dict[str, Any]]:
        return []


def test_ask_returns_the_route_retrieve_and_answer_stages() -> None:
    service = KnowledgeService(_Backend())

    answer = service.ask(_scope(), "Which documents describe purchase order approval?")

    assert set(answer.timings_ms) == {"route", "retrieve", "answer"}
    assert all(ms >= 0.0 for ms in answer.timings_ms.values())


class _Cache:
    def __init__(self, hit: Answer | None = None) -> None:
        self.hit = hit
        self.puts: list[Answer] = []

    def get(self, scope: Any, question: str) -> tuple[int, Answer | None]:
        return 0, self.hit

    def put(self, scope: Any, question: str, generation: int, answer: Answer) -> None:
        self.puts.append(answer)


def test_a_cold_answer_times_its_cache_read_and_write_as_one_cache_stage() -> None:
    cache = _Cache()
    service = KnowledgeService(_Backend(), cache=cache)

    answer = service.ask(_scope(), "Which documents describe purchase order approval?")

    assert set(answer.timings_ms) == {"cache", "route", "retrieve", "answer"}
    assert len(cache.puts) == 1


def test_a_cache_hit_reports_only_its_cache_stage() -> None:
    stored = Answer("hybrid", "stored text", (), None, {"route": 99.0})
    service = KnowledgeService(_Backend(), cache=_Cache(hit=stored))

    answer = service.ask(_scope(), "Which documents describe purchase order approval?")

    assert answer.cached == "exact"
    assert set(answer.timings_ms) == {"cache"}


def test_ask_timings_are_not_shared_between_calls() -> None:
    service = KnowledgeService(_Backend())

    first = service.ask(_scope(), "Which documents describe purchase order approval?")
    second = service.ask(_scope(), "Which documents describe invoice holds?")

    assert first.timings_ms is not second.timings_ms
    assert set(second.timings_ms) == {"route", "retrieve", "answer"}


def test_a_request_cannot_write_a_pre_invalidation_answer_into_the_new_generation() -> None:
    class RollingCache(_Cache):
        current_generation = 9

        def get(self, scope: Any, question: str) -> tuple[int, Answer | None]:
            return self.current_generation, None

        def put(self, scope: Any, question: str, generation: int, answer: Answer) -> None:
            assert generation == 9  # request observed a miss while generation 9 was current
            if generation != self.current_generation:
                raise RuntimeError("knowledge data changed during the request; retry")
            self.puts.append(answer)

    cache = RollingCache()

    class IngestDuringRetrieval(_Backend):
        def search(self, scope: Any, query: str, k: int) -> list[Any]:
            cache.current_generation += 1
            return []

    service = KnowledgeService(IngestDuringRetrieval(), cache=cache)
    with pytest.raises(RuntimeError, match="data changed"):
        service.ask(_scope(), "Which documents describe purchase order approval?")
    assert cache.puts == []
