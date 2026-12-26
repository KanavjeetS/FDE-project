"""Run the knowledge benchmark and write its report (PHASE_8_PLAN G8.2, G8.4, D12; task 8.9).

`make bench` runs `python -m ct_knowledge.bench.report`. It runs rows B0 to B8 over the question
set for
four bench users (no LLM, no network besides the local Keycloak and the local models), then runs the
end-to-end latency pass through the MCP HTTP endpoint, then writes:
  historical checked-in Gate 8 evidence is never overwritten
  build/kl-bench/results.json and report.md (the path the Makefile contract names)
Nothing written here contains a token, a password or a key; only names, counts and timings.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from ct_dataplane.db import connect, connect_app
from ct_dataplane.db import settings as dataplane_settings
from ct_knowledge.auth import load_users, principal_rows
from ct_knowledge.backend import model_dir
from ct_knowledge.bench.ablation import make_context, reranker_present, run_rows
from ct_knowledge.bench.common import (
    BENCH_USERS,
    BUILD_DIR,
    POOL,
    WARM_QUESTIONS,
    K,
    build_doc_map,
    load_questions,
)
from ct_knowledge.bench.latency import RESIDUAL_STAGE, run_http_latency
from ct_knowledge.bench.provenance import bind
from ct_knowledge.bench.receipts import begin_run, complete_run
from ct_knowledge.bench.safety import require_fixture, verify_connected_fixture
from ct_knowledge.ingest.embed import FastEmbedder
from ct_knowledge.retrieve.rerank import FastReranker

GUARD_THRESHOLD: Final = 0.97
HARD_NEGATIVE_MARKER: Final = "%DOC-HN-%"


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".") if abs(value) < 1e6 else f"{value:.0f}"
    return str(value)


def locations(owner: Any) -> list[tuple[str, str]]:
    with owner.transaction(), owner.cursor() as cur:
        cur.execute("SELECT content_hash, source_uri FROM kl.doc_location")
        return [(str(h), str(uri)) for h, uri in cur.fetchall()]


def seed_user_principals(owner: Any, rows: Sequence[tuple[str, str]]) -> None:
    """kl.user_principal per D6: the group rows of each user, from principals.json. Idempotent."""
    with owner.transaction(), owner.cursor() as cur:
        cur.executemany(
            "INSERT INTO kl.user_principal (username, principal) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            list(rows),
        )


def corpus_facts(
    owner: Any, questions: Sequence[Any], doc_map: Mapping[str, str]
) -> dict[str, Any]:
    with owner.transaction(), owner.cursor() as cur:
        cur.execute("SELECT version FROM kl.data_version WHERE id = 1")
        version = cur.fetchone()
        cur.execute("SELECT count(*) FROM kl.document")
        documents = cur.fetchone()
        cur.execute("SELECT count(*) FROM kl.chunk")
        chunks = cur.fetchone()
        cur.execute("SELECT count(*) FROM kl.doc_location")
        copies = cur.fetchone()
    expected = {doc for q in questions for doc in q.expected_docs}
    indexed = set(doc_map.values())
    return {
        "data_version": int(version[0]) if version else None,
        "documents": int(documents[0]) if documents else 0,
        "chunks": int(chunks[0]) if chunks else 0,
        "locations": int(copies[0]) if copies else 0,
        "expected_document_ids": len(expected),
        "expected_document_ids_indexed": len(expected & indexed),
    }


def near_duplicate_guard(owner: Any) -> dict[str, Any]:
    """D12: how many hard negatives a 0.97 cosine rule would merge with their nearest document,
    and how many of those the numeric guard (numbers_sig must match) keeps apart."""
    with owner.transaction(), owner.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT content_hash FROM kl.doc_location WHERE source_uri LIKE %s",
            (HARD_NEGATIVE_MARKER,),
        )
        hard = [str(row[0]) for row in cur.fetchall()]
        checked = merged = guard_blocks = 0
        for content_hash in hard:
            cur.execute(
                "SELECT embedding::text, numbers_sig FROM kl.chunk "
                "WHERE content_hash = %s AND ord = 0",
                (content_hash,),
            )
            own = cur.fetchone()
            if own is None:
                continue
            checked += 1
            cur.execute(
                "SELECT c.content_hash, c.numbers_sig, 1 - (c.embedding <=> %s::vector) AS cosine "
                "FROM kl.chunk AS c WHERE c.content_hash <> %s AND c.ord = 0 "
                "ORDER BY c.embedding <=> %s::vector LIMIT 1",
                (own[0], content_hash, own[0]),
            )
            nearest = cur.fetchone()
            if nearest is None or float(nearest[2]) < GUARD_THRESHOLD:
                continue
            merged += 1
            if nearest[1] != own[1]:
                guard_blocks += 1
    return {
        "threshold_cosine": GUARD_THRESHOLD,
        "hard_negatives_checked": checked,
        "merged_by_cosine_rule": merged,
        "kept_apart_by_numeric_guard": guard_blocks,
        "note": "a hard negative differs from its source by one number or date; the numeric guard "
        "(ADR-13 item 7) keeps those apart, the cosine-only rule would merge them",
    }


ROWS_HEADER: Final = (
    "| Row | Change | p50 ms | p95 ms | hit@10 | MRR | coverage@10 | distinct docs top 10 | "
    "short results | leaks | structured acc. | index bytes | embed calls | LLM tokens | cache |"
)
ROWS_SEPARATOR: Final = "| --- | --- | " + " | ".join(["---:"] * 12) + " | --- |"
BUDGET_HEADER: Final = (
    "| Route | n | p50 ms | p95 ms | budget p95 ms | server route p50 | server retrieve p50 | "
    "server retrieve p95 | verdict |"
)
BUDGET_SEPARATOR: Final = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"
STAGE_HEADER: Final = "| Route | Stage | n | p50 ms | p95 ms |"
STAGE_SEPARATOR: Final = "| --- | --- | ---: | ---: | ---: |"
# In the order a request passes through them. Stages after `answer` in this list are parts of
# retrieve (embed, sql, lookup, graph, rerank), so a reader sees where retrieve's time went.
STAGE_ORDER: Final = (
    "token_check",
    "cache",
    "route",
    "retrieve",
    "embed",
    "sql",
    "lookup",
    "graph",
    "rerank",
    "answer",
    RESIDUAL_STAGE,
)


def _cells(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _rows_table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [ROWS_HEADER, ROWS_SEPARATOR]
    for row in rows:
        if row["status"] != "measured":
            skipped = [row["id"], row["change"], f"SKIPPED: {row['reason']}"]
            lines.append(_cells(skipped + [""] * 12))
            continue
        cache = (
            ", ".join(f"{state} {count}" for state, count in sorted(row.get("cache", {}).items()))
            or "none"
        )
        structured = (
            f"{_fmt(row['structured_accuracy'])} "
            f"({row['structured_correct']}/{row['structured_pairs']})"
        )
        lines.append(
            _cells(
                [
                    row["id"],
                    row["change"],
                    _fmt(row["p50_ms"]),
                    _fmt(row["p95_ms"]),
                    _fmt(row["hit_at_10"]),
                    _fmt(row["mrr"]),
                    _fmt(row["expected_coverage_at_10"]),
                    _fmt(row["distinct_docs_top10"]),
                    f"{row['short_results']} of {row['retrieval_pairs']}",
                    f"{row['leaks']} of {row['leak_checks']}",
                    structured,
                    _fmt(row["index_bytes"]),
                    str(row["embed_calls"]),
                    str(row["llm_tokens"]),
                    cache,
                ]
            )
        )
    return lines


def _budget_table(latency: Mapping[str, Any]) -> list[str]:
    lines = [BUDGET_HEADER, BUDGET_SEPARATOR]
    for entry in [*latency["routes"], latency["cache_hit"]]:
        lines.append(
            _cells(
                [
                    str(entry["route"]),
                    str(entry["n"]),
                    _fmt(entry["p50_ms"]),
                    _fmt(entry["p95_ms"]),
                    _fmt(entry.get("budget_ms")),
                    _fmt(entry.get("server_route_p50_ms")),
                    _fmt(entry.get("server_retrieve_p50_ms")),
                    _fmt(entry.get("server_retrieve_p95_ms")),
                    str(entry["verdict"]),
                ]
            )
        )
    return lines


def _stage_rows(latency: Mapping[str, Any]) -> list[str]:
    """Per-stage p50 and p95 for each route, as the server timed them. Rerank is listed as not run
    when the run had no reranker, so its absence is stated rather than silent."""
    lines = [STAGE_HEADER, STAGE_SEPARATOR]
    for entry in latency["routes"]:
        stages = entry.get("stages", {})
        for name in STAGE_ORDER:
            if name not in stages:
                continue
            figures = stages[name]
            lines.append(
                _cells(
                    [
                        str(entry["route"]),
                        name,
                        str(figures["n"]),
                        _fmt(figures["p50_ms"]),
                        _fmt(figures["p95_ms"]),
                    ]
                )
            )
    if str(latency.get("rerank", {}).get("verdict", "")).startswith("NOT MEASURED"):
        lines.append(_cells(["hybrid", "rerank", "0", "not run", "not run"]))
    return lines


def render_markdown(results: Mapping[str, Any]) -> str:
    """The human-readable report. Every figure comes from the JSON next to it."""
    method = results["method"]
    data = results["data"]
    latency = results["latency_budget"]
    guard = results["dedup_guard_0_97"]
    lines = [
        "# Knowledge layer benchmark (Gate 8)",
        "",
        f"Generated {results['generated_at']} by `python -m ct_knowledge.bench.report`. "
        "Measured on the local dev stack (pgvector Postgres, Keycloak, CPU). LLM off: every answer "
        "is extractive, LLM tokens 0. Figures are measured unless marked otherwise.",
        "",
        "## Setup",
        "",
        f"- Data version {data['data_version']}: {data['documents']} documents, {data['chunks']} "
        f"chunks, "
        f"{data['locations']} locations (seeded generated corpus, not the owner's data; ADR-23).",
        f"- Questions: {method['questions']} (kinds: {method['kinds']}). Users: "
        f"{', '.join(method['users'])}. "
        f"{method['pairs_per_row']} question-user runs per row.",
        f"- Top k = {K}, pool = {POOL}. Embedder {method['embedder']} "
        f"({method['dim']} dimensions). "
        f""
        f"Reranker: {method['reranker']}.",
        f"- Expected document ids with at least one indexed copy: "
        f"{data['expected_document_ids_indexed']} "
        f"of {data['expected_document_ids']}.",
        "- hit@10: an expected document is in the top 10 distinct documents (allowed users only). "
        "MRR: reciprocal rank of the first expected document. coverage@10: expected documents "
        "found "
        "in the "
        "top 10, divided by min(expected, 10). leaks: a user who may not read a document got it "
        "back. "
        "Structured accuracy: the value equals the expected EUR total.",
        "",
        "## Ablation (B0 to B8)",
        "",
        *_rows_table(results["rows"]),
        "",
        "Row notes: B0 to B2 run as the owner role and filter after the search (no RLS); B3 onward "
        "run as the "
        "reader role with RLS. B6 onward answer structured questions from SQL metrics, and lookup "
        "questions with the documents linked to the record they name (the record itself is not a "
        "passage, so B6 to B8 would otherwise miss every lookup). That credit is not what the "
        "served lookup route returns (it returns the record only): B6 to B8 lookup pairs show "
        "whether the expected document is linked to the named record, and their latency includes "
        "one graph read per record. B7 and B8 report the "
        "repeat pass (served from the cache); their cold first pass is in `bench.json` as "
        "cold_p50_ms and "
        "cold_p95_ms. A structured answer in B0 to B5 is the sum of EUR amounts in the returned "
        "passages.",
        "",
        "## Latency budget (G8.4, D10, MCP HTTP on loopback)",
        "",
        f"Cold pass: {latency['cold_p50_ms']} ms p50, {latency['cold_p95_ms']} ms p95 over "
        f"{latency['pairs_per_pass']} calls. Repeat pass: {latency['repeat_p50_ms']} ms p50, "
        f"{latency['repeat_p95_ms']} ms p95, {latency['repeat_cached']} served from cache. "
        f"Failed requests: {latency['failed_requests']}.",
        "",
        *_budget_table(latency),
        "",
        "Per-stage figures (server timings for each cold-pass call, p50 and p95). retrieve "
        "includes its embed, sql, lookup, graph and rerank parts, so those rows break it down. "
        "serialise_and_transport is the client total less the token check and the server's "
        "cache, route, retrieve and answer stages: it is not timed on its own (it holds the MCP "
        "framework, JSON encoding and the loopback round trip). The audit row is written after "
        "the reply and is not in these figures.",
        "",
        *_stage_rows(latency),
        "",
        f"Overall latency verdict: **{latency['verdict']}**. The LLM stage is off (0 ms).",
        "",
        "## Near-duplicate guard at 0.97 cosine (D12)",
        "",
        f"Hard negatives checked: {guard['hard_negatives_checked']}. "
        "A 0.97 cosine rule would merge "
        f""
        f"{guard['merged_by_cosine_rule']} of them with their nearest document; the numeric guard "
        f"keeps "
        f"{guard['kept_apart_by_numeric_guard']} of those apart. {guard['note']}.",
        "",
    ]
    return "\n".join(lines)


def write_outputs(results: Mapping[str, Any], run_id: str, binding: dict[str, str]) -> list[Path]:
    """Write only the local output pair; keep original checked-in evidence immutable."""
    text = json.dumps(results, indent=2, sort_keys=True) + "\n"
    markdown = render_markdown(results)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    written = [BUILD_DIR / "results.json", BUILD_DIR / "report.md"]
    complete_run(BUILD_DIR, run_id, binding, text, markdown)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 8 mutates principals and clears answer-cache rows."
    )
    parser.add_argument(
        "--disposable-db", required=True, help="Exact dedicated local ct_bench_* database"
    )
    parser.add_argument("--run-id", required=True, help="Fresh operator-generated invocation ID")
    arguments = parser.parse_args(argv)
    run_id = begin_run(BUILD_DIR, arguments.run_id)
    values = dataplane_settings()
    require_fixture(values, arguments.disposable_db)
    binding = bind(values)
    started = time.perf_counter()
    questions = load_questions()
    principals = load_users()
    embedder = FastEmbedder(model_dir(values))
    reranker = FastReranker(model_dir(values)) if reranker_present(values) else None
    with connect(values) as owner, connect_app(values) as app:
        pg_version = verify_connected_fixture(owner, arguments.disposable_db)
        verify_connected_fixture(app, arguments.disposable_db)
        doc_map = build_doc_map(locations(owner))
        seed_user_principals(owner, principal_rows(principals))
        ctx = make_context(
            values, principals, doc_map, owner=owner, app=app, embedder=embedder, reranker=reranker
        )
        rows = run_rows(ctx, questions)
        facts = corpus_facts(owner, questions, doc_map)
        guard = near_duplicate_guard(owner)
        version = ctx.version

    def purge_cache() -> None:
        with connect(values) as conn, conn.transaction(), conn.cursor() as cur:
            verify_connected_fixture(conn, arguments.disposable_db)
            cur.execute("DELETE FROM kl.answer_cache WHERE data_version = %s", (version,))

    latency = run_http_latency(values, questions, purge_cache=purge_cache, embedder=embedder)
    results: dict[str, Any] = {
        "fixture_provenance": {
            "postgres_version": pg_version,
            "run_id": run_id,
            "binding": binding,
            "scope": "operator-declared disposable local dataset; not a deployment",
        },
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "data": {
            "data_version": facts["data_version"],
            "documents": facts["documents"],
            "chunks": facts["chunks"],
            "locations": facts["locations"],
            "expected_document_ids": facts["expected_document_ids"],
            "expected_document_ids_indexed": facts["expected_document_ids_indexed"],
        },
        "method": {
            "questions": len(questions),
            "kinds": ", ".join(
                f"{kind} {sum(1 for q in questions if q.kind == kind)}"
                for kind in sorted({q.kind for q in questions})
            ),
            "users": list(BENCH_USERS),
            "pairs_per_row": len(questions) * len(BENCH_USERS),
            "k": K,
            "pool": POOL,
            "warm_questions": sorted(WARM_QUESTIONS),
            "embedder": embedder.model_id,
            "dim": embedder.dim,
            "reranker": "present" if reranker is not None else "absent (B5 skipped)",
            "llm": "off",
        },
        "rows": rows,
        "dedup_guard_0_97": guard,
        "latency_budget": latency,
    }
    if bind(values) != binding:
        raise ValueError("source, configuration or workload changed during the benchmark")
    for path in write_outputs(results, run_id, binding):
        print(f"wrote {path}")
    print(render_markdown(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
