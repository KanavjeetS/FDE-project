"""G8.4: the per-stage latency figures (bench/latency.py) and their table in the report.

Offline: the samples are built in memory. The live figures come from `make bench` (bench.json).
"""

from __future__ import annotations

from typing import Any

from ct_knowledge.bench import latency as lat
from ct_knowledge.bench import report as rep


def _served(
    route: str,
    ms: float,
    stages: dict[str, float],
    token_ms: float | None = None,
) -> lat.Served:
    return lat.Served(
        "ct-buyer",
        200,
        True,
        route,
        "none",
        ms,
        stages.get("route"),
        stages.get("retrieve"),
        stages=stages,
        token_ms=token_ms,
    )


def test_each_recorded_stage_gets_its_p50_and_p95_and_count() -> None:
    samples = [
        _served("hybrid", 100.0, {"route": 0.2, "retrieve": 80.0, "embed": 30.0, "answer": 1.0}),
        _served("hybrid", 200.0, {"route": 0.4, "retrieve": 150.0, "embed": 40.0, "answer": 2.0}),
    ]

    stages = lat._route_entry("hybrid", samples)["stages"]

    assert stages["embed"] == {"n": 2, "p50_ms": 30.0, "p95_ms": 40.0}
    assert stages["retrieve"]["n"] == 2
    assert stages["answer"]["p95_ms"] == 2.0


def test_the_token_check_stage_comes_from_the_server_timing_header() -> None:
    samples = [
        _served("sql", 40.0, {"route": 0.1, "retrieve": 10.0, "sql": 9.0, "answer": 0.5}, 1.2)
    ]

    stages = lat._route_entry("sql", samples)["stages"]

    assert stages["token_check"] == {"n": 1, "p50_ms": 1.2, "p95_ms": 1.2}


def test_serialise_and_transport_is_the_client_total_less_the_measured_server_stages() -> None:
    sample = _served("hybrid", 100.0, {"route": 1.0, "retrieve": 80.0, "answer": 2.0}, token_ms=3.0)

    stages = lat._route_entry("hybrid", [sample])["stages"]

    # 100 ms client total, less 3 ms token check and 1 + 80 + 2 ms of the answer's own stages.
    assert stages["serialise_and_transport"]["p50_ms"] == 14.0


def test_the_residual_stage_is_never_negative() -> None:
    sample = _served("hybrid", 10.0, {"route": 1.0, "retrieve": 9.0, "answer": 2.0}, token_ms=0.5)

    stages = lat._route_entry("hybrid", [sample])["stages"]

    assert stages["serialise_and_transport"]["p50_ms"] == 0.0


def test_a_sample_without_stages_has_no_stage_figures() -> None:
    entry = lat._route_entry("hybrid", [_served("hybrid", 100.0, {})])

    assert entry["stages"] == {}


def _latency_with(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "routes": [entry],
        "cache_hit": {
            "route": "cache hit",
            "n": 0,
            "p50_ms": None,
            "p95_ms": None,
            "budget_ms": 20.0,
            "verdict": "NO SAMPLES",
        },
        "rerank": {
            "route": "hybrid + rerank",
            "budget_ms": 800.0,
            "verdict": "NOT MEASURED (rerank is off: no reranker model)",
        },
    }


def test_the_stage_table_lists_each_stage_and_marks_rerank_as_not_run() -> None:
    entry = lat._route_entry(
        "hybrid",
        [
            _served(
                "hybrid", 100.0, {"route": 0.2, "retrieve": 80.0, "embed": 30.0, "answer": 1.0}, 1.0
            )
        ],
    )

    text = "\n".join(rep._stage_rows(_latency_with(entry)))

    for stage in ("token_check", "route", "embed", "retrieve", "answer", "serialise_and_transport"):
        assert f"| {stage} |" in text
    assert "| hybrid | rerank | 0 | not run | not run |" in text
