"""G8.2 and G8.4: the bench evidence is complete and meets the plan's thresholds.

Reads fresh build/kl-bench/results.json, written by `make bench`. A historical receipt is not a
fresh run. The thresholds are the plan's D10
latency budget (p95 at most 300 ms hybrid, 100 ms SQL and lookup, 20 ms cache hit, 800 ms with
rerank),
zero leaks and zero LLM tokens. A threshold the measured run does not meet FAILS. No threshold is
lowered here: a FAIL is a finding for ADR-23, not a reason to move a budget.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from ct_dataplane.db import settings
from ct_knowledge.bench.provenance import bind
from ct_knowledge.bench.receipts import read_complete
from gate8.support import BENCH_JSON, BENCH_MD, BENCH_ROW_IDS, BUILD_REPORT, BUILD_RESULTS

BUDGET_HYBRID_MS = 300.0
BUDGET_SQL_LOOKUP_MS = 100.0
BUDGET_CACHE_HIT_MS = 20.0
BUDGET_RERANK_MS = 800.0
# The stages a request on each route passes through (ct_knowledge/timing.py, latency.py). The
# serialise_and_transport residual is the client total less the measured stages.
_COMMON_STAGES = (
    "token_check",
    "cache",
    "route",
    "retrieve",
    "answer",
    "serialise_and_transport",
)
REQUIRED_STAGES = {
    "hybrid": (*_COMMON_STAGES, "embed", "sql"),
    "sql": (*_COMMON_STAGES, "sql"),
    "lookup": (*_COMMON_STAGES, "lookup"),
}
REQUIRED_MEASURED_FIELDS = (
    "p50_ms",
    "p95_ms",
    "hit_at_10",
    "distinct_docs_top10",
    "short_results",
    "retrieval_pairs",
    "index_bytes",
    "embed_calls",
    "llm_tokens",
)


def _document() -> dict[str, Any]:
    if not BUILD_RESULTS.is_file():
        pytest.fail(f"{BUILD_RESULTS} is missing: run make bench against a dedicated fixture")
    return read_complete(BUILD_RESULTS.parent, os.environ.get("BENCH_RUN_ID", ""), bind(settings()))


def _latency_entry(name: str) -> dict[str, Any]:
    latency = _document()["latency_budget"]
    for entry in [*latency["routes"], latency["cache_hit"]]:
        if entry["route"] == name:
            return dict(entry)
    pytest.fail(f"the latency report has no entry for {name!r}")


def test_the_bench_wrote_its_evidence_and_build_files() -> None:
    for path in (BENCH_JSON, BENCH_MD, BUILD_REPORT, BUILD_RESULTS):
        assert path.is_file(), (
            f"{path} is missing: check historical evidence and run make bench for fresh outputs"
        )


def test_rows_b0_to_b8_are_all_present() -> None:
    ids = [row["id"] for row in _document()["rows"]]

    assert ids == list(BENCH_ROW_IDS)


def test_every_measured_row_has_its_figures() -> None:
    for row in _document()["rows"]:
        if row["status"] == "skipped":
            assert row.get("reason"), f"row {row['id']} is skipped without a reason"
            continue
        assert row["status"] == "measured", f"row {row['id']} has status {row['status']!r}"
        for field in REQUIRED_MEASURED_FIELDS:
            assert row.get(field) is not None, f"row {row['id']} has no {field}"


def test_b5_is_either_measured_or_recorded_as_skipped_with_a_reason() -> None:
    b5 = next(row for row in _document()["rows"] if row["id"] == "B5")

    assert b5["status"] in ("measured", "skipped")
    if b5["status"] == "skipped":
        assert "reranker" in b5["reason"], "the skip must name the missing reranker"


def test_no_row_calls_an_llm() -> None:
    for row in _document()["rows"]:
        if row["status"] == "measured":
            assert row["llm_tokens"] == 0, f"row {row['id']} spent LLM tokens"


def test_no_row_returns_a_document_to_a_user_who_may_not_read_it() -> None:
    for row in _document()["rows"]:
        if row["status"] == "measured":
            assert row["leaks"] == 0, f"row {row['id']} leaked {row['leaks']} documents"
            assert row["leak_checks"] > 0, (
                f"row {row['id']} ran no leak check (no positive control)"
            )


def test_the_latency_pass_covers_200_question_user_runs_with_no_failed_request() -> None:
    document = _document()
    latency = document["latency_budget"]

    # Every question-user pair of the run (55 questions x 4 users = 220 since the on-hold questions
    # Q41..Q45 were added), and never fewer than the 200 the gate asks for.
    assert latency["pairs_per_pass"] == document["method"]["pairs_per_row"]
    assert latency["pairs_per_pass"] >= 200
    assert latency["failed_requests"] == 0


def test_the_latency_report_has_per_stage_figures_for_hybrid() -> None:
    hybrid = _latency_entry("hybrid")

    assert hybrid["server_route_p50_ms"] is not None
    assert hybrid["server_retrieve_p50_ms"] is not None
    assert hybrid["server_retrieve_p95_ms"] is not None


@pytest.mark.parametrize("route", sorted(REQUIRED_STAGES))
def test_every_stage_of_the_plan_has_p50_and_p95_for_each_route(route: str) -> None:
    """G8.4 lists the stages. Each route's stages are the ones its request passes through: a stage
    absent from the report fails here rather than being folded into the client total."""
    stages = _latency_entry(route)["stages"]

    for name in REQUIRED_STAGES[route]:
        figures = stages.get(name)
        assert figures is not None, f"the {route} route has no {name} stage in bench.json"
        assert figures["p50_ms"] is not None, f"{route} {name} has no p50"
        assert figures["p95_ms"] is not None, f"{route} {name} has no p95"


def test_rerank_is_measured_or_recorded_as_not_run_with_its_reason() -> None:
    rerank = _document()["latency_budget"]["rerank"]

    assert rerank["verdict"].startswith(("NOT MEASURED", "PASS", "FAIL")), rerank["verdict"]


def test_hybrid_p95_is_within_the_d10_budget_of_300_ms() -> None:
    p95 = _latency_entry("hybrid")["p95_ms"]

    assert p95 is not None and p95 <= BUDGET_HYBRID_MS, (
        f"hybrid p95 {p95} ms is over the {BUDGET_HYBRID_MS:g} ms D10 budget"
    )


def test_sql_p95_is_within_the_d10_budget_of_100_ms() -> None:
    p95 = _latency_entry("sql")["p95_ms"]

    assert p95 is not None and p95 <= BUDGET_SQL_LOOKUP_MS, (
        f"SQL p95 {p95} ms is over the {BUDGET_SQL_LOOKUP_MS:g} ms D10 budget"
    )


def test_lookup_p95_is_within_the_d10_budget_of_100_ms() -> None:
    p95 = _latency_entry("lookup")["p95_ms"]

    assert p95 is not None and p95 <= BUDGET_SQL_LOOKUP_MS, (
        f"lookup p95 {p95} ms is over the {BUDGET_SQL_LOOKUP_MS:g} ms D10 budget"
    )


def test_cache_hit_p95_is_within_the_d10_budget_of_20_ms() -> None:
    p95 = _latency_entry("cache hit")["p95_ms"]

    assert p95 is not None and p95 <= BUDGET_CACHE_HIT_MS, (
        f"cache-hit p95 {p95} ms is over the {BUDGET_CACHE_HIT_MS:g} ms D10 budget"
    )


def test_the_rerank_row_is_within_800_ms_or_is_skipped_for_no_reranker() -> None:
    b5 = next(row for row in _document()["rows"] if row["id"] == "B5")
    if b5["status"] == "skipped":
        pytest.skip(f"B5 rerank not measured: {b5['reason']} (plan cut 3)")
    p95 = b5["p95_ms"]

    assert p95 is not None and p95 <= BUDGET_RERANK_MS, (
        f"rerank row p95 {p95} ms is over the {BUDGET_RERANK_MS:g} ms D10 budget"
    )
