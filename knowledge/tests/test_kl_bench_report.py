"""Task 8.9: the benchmark report and the latency pass (bench/report.py, bench/latency.py).

The report functions run on a scripted cursor and on synthetic results. The latency verdicts are
checked on synthetic samples. Nothing here starts a server, logs in or writes the evidence folder.
"""

from __future__ import annotations

import json
import socket
import urllib.request
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from ct_knowledge.bench import latency as lat
from ct_knowledge.bench import report as rep
from ct_knowledge.bench.common import Question


class ScriptedCursor:
    """Returns one scripted result per execute call, in order."""

    def __init__(self, results: Sequence[Sequence[tuple[Any, ...]]]) -> None:
        self._results = [list(rows) for rows in results]
        self._rows: list[tuple[Any, ...]] = []
        self.executed: list[str] = []
        self.many: list[tuple[str, list[tuple[Any, ...]]]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append(sql)
        self._rows = self._results.pop(0) if self._results else []

    def executemany(self, sql: str, rows: Sequence[tuple[Any, ...]]) -> None:
        self.many.append((sql, list(rows)))

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class ScriptedOwner:
    def __init__(self, cursor: ScriptedCursor) -> None:
        self._cursor = cursor

    def transaction(self) -> Any:
        return nullcontext()

    def cursor(self) -> Any:
        return nullcontext(self._cursor)


def _question(qid: str, docs: tuple[str, ...]) -> Question:
    return Question(
        id=qid,
        text="q",
        kind="unstructured",
        expected_docs=docs,
        expected_value=None,
        allowed=frozenset({"ct-buyer"}),
        denied=frozenset(),
    )


def test_fmt_shows_missing_values_and_trims_floats() -> None:
    assert rep._fmt(None) == "n/a"
    assert rep._fmt(0.5) == "0.5"
    assert rep._fmt(2.0) == "2"
    assert rep._fmt(0.0) == "0"
    assert rep._fmt(12345678.0) == "12345678"
    assert rep._fmt(7) == "7"
    assert rep._fmt("text") == "text"


def test_corpus_facts_reads_counts_and_the_indexed_expected_documents() -> None:
    cursor = ScriptedCursor(
        [[(1,)], [(5692,)], [(5890,)], [(6002,)]]  # version, documents, chunks, locations
    )
    questions = [_question("Q01", ("DOC-000001", "DOC-000002")), _question("Q02", ("DOC-000009",))]

    facts = rep.corpus_facts(ScriptedOwner(cursor), questions, {"h1": "DOC-000001"})

    assert facts == {
        "data_version": 1,
        "documents": 5692,
        "chunks": 5890,
        "locations": 6002,
        "expected_document_ids": 3,
        "expected_document_ids_indexed": 1,
    }


def test_corpus_facts_on_an_empty_database_has_zero_counts() -> None:
    cursor = ScriptedCursor([[], [], [], []])

    facts = rep.corpus_facts(ScriptedOwner(cursor), [], {})

    assert facts["data_version"] is None
    assert facts["documents"] == 0
    assert facts["chunks"] == 0


def test_locations_returns_hash_and_uri_pairs() -> None:
    cursor = ScriptedCursor([[("h1", "enterprise/s3/DOC-000001.md")]])

    assert rep.locations(ScriptedOwner(cursor)) == [("h1", "enterprise/s3/DOC-000001.md")]


def test_seed_user_principals_inserts_the_rows_idempotently() -> None:
    cursor = ScriptedCursor([])

    rep.seed_user_principals(ScriptedOwner(cursor), [("ct-buyer", "group:procurement")])

    (sql, rows) = cursor.many[0]
    assert "ON CONFLICT DO NOTHING" in sql
    assert rows == [("ct-buyer", "group:procurement")]


def test_near_duplicate_guard_counts_a_merge_the_numeric_guard_keeps_apart() -> None:
    cursor = ScriptedCursor(
        [
            [("h1",)],  # hard negatives
            [("[0.1,0.2]", "sig-own")],  # the hard negative's first chunk
            [("h2", "sig-other", 0.98)],  # its nearest document, above 0.97
        ]
    )

    guard = rep.near_duplicate_guard(ScriptedOwner(cursor))

    assert guard["hard_negatives_checked"] == 1
    assert guard["merged_by_cosine_rule"] == 1
    assert guard["kept_apart_by_numeric_guard"] == 1
    assert guard["threshold_cosine"] == 0.97


def test_near_duplicate_guard_does_not_merge_below_the_threshold() -> None:
    cursor = ScriptedCursor(
        [
            [("h1",)],
            [("[0.1,0.2]", "sig")],
            [("h2", "sig", 0.5)],
        ]
    )

    guard = rep.near_duplicate_guard(ScriptedOwner(cursor))

    assert guard["hard_negatives_checked"] == 1
    assert guard["merged_by_cosine_rule"] == 0
    assert guard["kept_apart_by_numeric_guard"] == 0


def test_near_duplicate_guard_skips_a_hard_negative_without_a_chunk() -> None:
    cursor = ScriptedCursor([[("h1",)], []])

    guard = rep.near_duplicate_guard(ScriptedOwner(cursor))

    assert guard["hard_negatives_checked"] == 0
    assert guard["merged_by_cosine_rule"] == 0


def _measured_row(row_id: str) -> dict[str, Any]:
    return {
        "id": row_id,
        "change": f"change {row_id}",
        "status": "measured",
        "p50_ms": 10.0,
        "p95_ms": 20.5,
        "hit_at_10": 0.5,
        "mrr": 0.25,
        "expected_coverage_at_10": 0.4,
        "distinct_docs_top10": 3.0,
        "short_results": 1,
        "retrieval_pairs": 10,
        "leaks": 0,
        "leak_checks": 4,
        "structured_accuracy": 1.0,
        "structured_correct": 4,
        "structured_pairs": 4,
        "index_bytes": 1024,
        "embed_calls": 0,
        "llm_tokens": 0,
        "cache": {"exact": 3, "none": 1},
    }


def _results() -> dict[str, Any]:
    route = {
        "route": "hybrid",
        "n": 2,
        "p50_ms": 100.0,
        "p95_ms": 320.0,
        "server_route_p50_ms": 0.2,
        "server_retrieve_p50_ms": 90.0,
        "server_retrieve_p95_ms": 200.0,
        "budget_ms": 300.0,
        "verdict": "FAIL",
    }
    cache = {
        "route": "cache hit",
        "n": 2,
        "p50_ms": 5.0,
        "p95_ms": 6.0,
        "budget_ms": 20.0,
        "verdict": "PASS",
    }
    return {
        "generated_at": "2026-12-20T00:00:00+00:00",
        "data": {
            "data_version": 1,
            "documents": 10,
            "chunks": 20,
            "locations": 30,
            "expected_document_ids": 5,
            "expected_document_ids_indexed": 5,
        },
        "method": {
            "questions": 50,
            "kinds": "lookup 10, unstructured 40",
            "users": ["ct-admin", "ct-buyer"],
            "pairs_per_row": 100,
            "k": 10,
            "pool": 50,
            "embedder": "BAAI/bge-small-en-v1.5",
            "dim": 384,
            "reranker": "absent (B5 skipped)",
        },
        "rows": [
            _measured_row("B0"),
            {
                "id": "B5",
                "change": "change B5",
                "status": "skipped",
                "reason": "reranker model not in KL_MODEL_DIR",
            },
        ],
        "dedup_guard_0_97": {
            "threshold_cosine": 0.97,
            "hard_negatives_checked": 2,
            "merged_by_cosine_rule": 2,
            "kept_apart_by_numeric_guard": 2,
            "note": "numbers differ",
        },
        "latency_budget": {
            "cold_p50_ms": 50.0,
            "cold_p95_ms": 300.0,
            "pairs_per_pass": 100,
            "repeat_p50_ms": 5.0,
            "repeat_p95_ms": 6.0,
            "repeat_cached": 100,
            "failed_requests": 0,
            "verdict": "FAIL",
            "routes": [route],
            "cache_hit": cache,
        },
    }


def test_rows_table_has_a_line_per_row_and_names_a_skip() -> None:
    lines = rep._rows_table(_results()["rows"])

    assert lines[0].startswith("| Row | Change |")
    assert lines[2].startswith("| B0 | change B0 | 10 | 20.5 | 0.5 | 0.25 | 0.4 | 3 | 1 of 10 |")
    assert "| 0 of 4 |" in lines[2]
    assert "| 1 (4/4) |" in lines[2]
    assert "exact 3, none 1" in lines[2]
    assert "SKIPPED: reranker model not in KL_MODEL_DIR" in lines[3]


def test_budget_table_lists_each_route_and_the_cache_hit() -> None:
    lines = rep._budget_table(_results()["latency_budget"])

    assert lines[2].startswith("| hybrid | 2 | 100 | 320 | 300 | 0.2 | 90 | 200 | FAIL |")
    assert lines[3].startswith("| cache hit | 2 | 5 | 6 | 20 |")


def test_render_markdown_states_the_measured_figures_and_the_verdict() -> None:
    markdown = rep.render_markdown(_results())

    assert markdown.startswith("# Knowledge layer benchmark (Gate 8)")
    assert "Data version 1: 10 documents, 20 chunks, 30 locations" in markdown
    assert "Overall latency verdict: **FAIL**" in markdown
    assert "Hard negatives checked: 2." in markdown
    assert "| B0 |" in markdown
    assert "## Latency budget (G8.4, D10, MCP HTTP on loopback)" in markdown


def test_write_outputs_writes_the_evidence_and_build_pairs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    evidence = tmp_path / "evidence"
    build = tmp_path / "build"
    monkeypatch.setattr(rep, "EVIDENCE_DIR", evidence)
    monkeypatch.setattr(rep, "BUILD_DIR", build)
    results = _results()

    written = rep.write_outputs(results)

    assert [p.name for p in written] == ["bench.json", "bench.md", "results.json", "report.md"]
    assert json.loads((evidence / "bench.json").read_text("utf-8")) == results
    assert (evidence / "bench.md").read_text("utf-8") == rep.render_markdown(results)
    assert json.loads((build / "results.json").read_text("utf-8")) == results
    assert (build / "report.md").read_text("utf-8") == rep.render_markdown(results)


def test_route_entry_verdicts_follow_the_budget() -> None:
    fast = [lat.Served("u", 200, True, "hybrid", "none", 100.0, None, None)] * 3
    slow = [lat.Served("u", 200, True, "hybrid", "none", 400.0, None, None)] * 3

    assert lat._route_entry("hybrid", fast)["verdict"] == "PASS"
    assert lat._route_entry("hybrid", slow)["verdict"] == "FAIL"
    assert lat._route_entry("hybrid", [])["verdict"] == "NO SAMPLES"
    assert lat._route_entry("graph", fast)["verdict"].startswith("NO BUDGET")


def test_evaluate_passes_when_every_budget_holds_and_fails_on_a_failed_request() -> None:
    cold = [
        lat.Served("u", 200, True, "hybrid", "none", 100.0, None, None),
        lat.Served("u", 200, True, "sql", "none", 50.0, None, None),
        lat.Served("u", 200, True, "lookup", "none", 60.0, None, None),
    ]
    repeat = [lat.Served("u", 200, True, "hybrid", "exact", 5.0, None, None)]

    report = lat.evaluate(cold, repeat)

    assert [entry["verdict"] for entry in report["routes"]] == [
        "PASS",
        "PASS",
        "PASS",
        "NO BUDGET (D10 sets none for this route)",
    ]
    assert report["cache_hit"]["verdict"] == "PASS"
    assert report["rerank"]["verdict"].startswith("NOT MEASURED")
    assert report["verdict"] == "PASS"

    broken = [*cold, lat.Served("u", 500, False, "", "none", 1.0, None, None)]
    assert lat.evaluate(broken, repeat)["verdict"] == "FAIL"


def test_evaluate_with_no_samples_has_no_verdict() -> None:
    report = lat.evaluate([], [])

    assert report["verdict"] == "NO SAMPLES"
    assert report["cache_hit"]["verdict"] == "NO SAMPLES"


def test_served_reads_the_answer_route_and_stage_timings() -> None:
    body = {
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "route": "sql",
                            "cached": "none",
                            "timings_ms": {"route": 0.2, "retrieve": 12.5},
                        }
                    ),
                }
            ]
        }
    }

    served = lat._served("ct-buyer", 200, body, 33.0)

    assert served.ok is True
    assert served.route == "sql"
    assert served.route_ms == 0.2
    assert served.retrieve_ms == 12.5
    assert served.ms == 33.0


def test_served_marks_an_error_reply_as_not_ok() -> None:
    error = {"result": {"isError": True, "content": [{"type": "text", "text": "{}"}]}}

    served = lat._served("ct-buyer", 401, error, 4.0)

    assert served.ok is False
    assert served.route == ""


def test_tool_payload_reads_json_text_and_is_empty_on_failure() -> None:
    good = {"result": {"content": [{"type": "text", "text": '{"a": 1}'}]}}

    assert lat.tool_payload(good) == {"a": 1}
    assert lat.tool_payload({"result": {"isError": True}}) == {}
    assert lat.tool_payload(None) == {}
    assert lat.tool_payload({"result": {"content": [{"type": "text", "text": "not json"}]}}) == {}
    assert lat.tool_payload({"result": {"content": []}}) == {}
    assert lat.tool_payload({"result": {"content": [{"type": "text", "text": "[1]"}]}}) == {}


def test_tokens_for_names_a_missing_password_variable_but_never_prints_a_value(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(lat, "password_envs", lambda: {"ct-buyer": "CT_PW_BUYER"})

    try:
        lat.tokens_for({}, "http://localhost:8180/auth/realms/openfoundry", ["ct-buyer"])
    except RuntimeError as exc:
        message = str(exc)
    else:  # pragma: no cover - the call must fail without the variable
        raise AssertionError("expected a RuntimeError")
    assert "CT_PW_BUYER" in message


def test_fetch_token_returns_the_access_token_from_the_password_grant(monkeypatch: Any) -> None:
    class _Reply:
        def __enter__(self) -> _Reply:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"access_token": "tok-123"}).encode("utf-8")

    def fake_urlopen(request: Any, timeout: float) -> _Reply:
        assert request.full_url.endswith("/protocol/openid-connect/token")
        assert b"grant_type=password" in request.data
        return _Reply()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert lat.fetch_token("http://issuer", "ct-buyer", "pw") == "tok-123"


def test_fetch_token_refuses_a_reply_without_a_token(monkeypatch: Any) -> None:
    class _Reply:
        def __enter__(self) -> _Reply:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return b'{"error": "invalid_grant"}'

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Reply())

    try:
        lat.fetch_token("http://issuer", "ct-buyer", "pw")
    except RuntimeError as exc:
        assert "ct-buyer" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected a RuntimeError")


def test_port_open_is_false_for_a_port_nothing_listens_on() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]

    assert lat.port_open("127.0.0.1", free) is False
