"""The agent benchmark: how much an LLM agent saves when it answers P2P questions through the
ontology and knowledge layer (arm B) instead of digging through raw data and docs (arm A).

Both arms run the same model, the same questions and the same gold answers. Arm A has five tools
over the raw schemas and docs/*.md (context_raw). Arm B has the three MCP tools of ct_knowledge
(context_ontology). The loop, the output schema and the preamble are shared (context_agent).

    python -m ct_assistant.evals.context_bench --mode static
        no model call. Per arm, the characters (and an ESTIMATE of tokens) the arm must put in front
        of the model: the preamble, the tool definitions and the knowledge it must learn. It reads
        the visible columns from information_schema with one read-only SELECT on the local database.
    python -m ct_assistant.evals.context_bench --mode live [--reps N] [--budget-usd X]
        a real model, both arms, every question. Needs a credential (model/select.py) and stops at
        the budget (exit 3), writing what it has.

Grading: a structured question is correct when answer_eur, quantised to cents, equals the expected
EUR value. A lookup question is correct only when the answer text names the expected fact and the
sources name every expected document id (see LOOKUP_RULE). Output: docs/evidence/agent-bench/.

Exit codes: 0 done; 2 usage or configuration error; 3 the budget stopped the live run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

import anthropic
import psycopg

from ct_assistant.config import ConfigError, Settings
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.evals.context_agent import (
    ANSWER_SCHEMA,
    EFFORT,
    MAX_TURNS,
    PREAMBLE,
    STOP_BUDGET,
    AgentResult,
    FinalAnswer,
    ToolRuntime,
    run_agent,
)
from ct_assistant.evals.context_ontology import (
    OntologyTools,
    open_knowledge_service,
    tool_definitions,
)
from ct_assistant.evals.context_raw import (
    DOCS_DIR,
    REPO_ROOT,
    SCHEMAS,
    TOOL_ROLE,
    RawTools,
    raw_tool_definitions,
)
from ct_assistant.evals.context_report import (
    CallRecord,
    StaticArm,
    build_static_report,
    compare,
    render_live_markdown,
    render_static_markdown,
    summarise,
)
from ct_assistant.model.base import ModelCallError, ModelClient, ModelError
from ct_assistant.model.select import select_client
from ct_dataplane.db import settings as dataplane_settings
from ct_knowledge.auth import load_users
from ct_knowledge.bench.common import scope_for
from ct_knowledge.metrics import load_catalog

ARMS: Final[tuple[str, ...]] = ("raw", "ontology")
KINDS: Final[tuple[str, ...]] = ("structured", "lookup")
DEFAULT_BUDGET_USD: Final = Decimal("10")
CENT: Final = Decimal("0.01")
EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
EXIT_BUDGET: Final = 3
DEFAULT_OUT: Final = REPO_ROOT / "docs" / "evidence" / "agent-bench"
QUESTIONS_PATH: Final = REPO_ROOT / "data" / "raw" / "enterprise" / "questions.jsonl"
BENCH_JSON: Final = REPO_ROOT / "docs" / "evidence" / "gate8" / "bench.json"
METRICS_PATH: Final = REPO_ROOT / "knowledge" / "config" / "metrics.yaml"
RUN_AS: Final = "ct-admin"
STRUCTURED_RULE: Final = "structured: answer_eur, quantised to cents, equals expected_value"
LOOKUP_RULE: Final = (
    "lookup: answer_text contains expected_fact, and the sources contain every expected "
    "document id (case-insensitive)"
)
SURFACE_QUERY: Final = (
    "SELECT table_schema, table_name, column_name, data_type, is_nullable "
    "FROM information_schema.columns WHERE table_schema = ANY(%s) "
    "ORDER BY table_schema, table_name, ordinal_position"
)
GATE8_ROWS: Final[Mapping[str, str]] = {
    "B0": "naive vector baseline (exact scan, top 10)",
    "B6": "router: lookup, SQL metric, graph, hybrid",
    "B7": "router plus caches (exact, semantic, precomputed)",
}


class UsageError(ValueError):
    """A bad argument, a missing input file, or a value the benchmark refuses."""


@dataclass(frozen=True)
class Paths:
    """Where the benchmark reads and writes. The defaults are the repository's own locations."""

    questions: Path
    bench_json: Path
    metrics: Path
    docs: Path
    out: Path


def default_paths() -> Paths:
    return Paths(
        questions=QUESTIONS_PATH,
        bench_json=BENCH_JSON,
        metrics=METRICS_PATH,
        docs=DOCS_DIR,
        out=DEFAULT_OUT,
    )


@dataclass(frozen=True)
class BenchQuestion:
    """One question from questions.jsonl. `run_as` is the identity both arms use for it: ct-admin
    where the question allows it, else the first allowed user in name order."""

    id: str
    kind: str
    text: str
    expected_value: Decimal | None
    expected_fact: str
    expected_docs: tuple[str, ...]
    run_as: str


@dataclass(frozen=True)
class Grade:
    correct: bool
    rule: str


def choose_user(allowed: Sequence[str]) -> str:
    if RUN_AS in allowed:
        return RUN_AS
    if not allowed:
        raise UsageError("a question allows no user to read it")
    return sorted(allowed)[0]


def load_questions(path: Path, kinds: Sequence[str]) -> list[BenchQuestion]:
    """The questions of the requested kinds, in file order. Refuses a structured question without
    a EUR value and a lookup question without its fact and documents: those cannot be graded."""
    questions: list[BenchQuestion] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        kind = str(raw.get("kind"))
        if kind not in kinds:
            continue
        qid = str(raw["id"])
        value = raw.get("expected_value")
        fact = raw.get("expected_fact")
        docs = tuple(str(doc) for doc in raw.get("expected_doc_ids") or [])
        if kind == "structured" and value is None:
            raise UsageError(f"{qid}: a structured question has no expected_value")
        if kind == "lookup" and (not fact or not docs):
            raise UsageError(f"{qid}: a lookup question needs expected_fact and expected_doc_ids")
        allowed = sorted(str(user) for user in raw["users"]["allowed"])
        questions.append(
            BenchQuestion(
                id=qid,
                kind=kind,
                text=str(raw["question"]),
                expected_value=None
                if value is None
                else Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP),
                expected_fact="" if fact is None else str(fact),
                expected_docs=docs,
                run_as=choose_user(allowed),
            )
        )
    return questions


def grade(question: BenchQuestion, answer: FinalAnswer | None) -> Grade:
    """Score one answer against the question's gold answer. No answer is never correct."""
    if question.kind == "structured":
        correct = (
            answer is not None
            and answer.answer_eur is not None
            and question.expected_value is not None
            and answer.answer_eur.quantize(CENT, rounding=ROUND_HALF_UP) == question.expected_value
        )
        return Grade(correct=bool(correct), rule=STRUCTURED_RULE)
    if answer is None or not question.expected_fact:
        return Grade(correct=False, rule=LOOKUP_RULE)
    text = answer.answer_text.lower()
    sources = " ".join(answer.sources).lower()
    named = question.expected_fact.lower() in text
    cited = all(doc.lower() in sources for doc in question.expected_docs)
    return Grade(correct=named and cited, rule=LOOKUP_RULE)


def make_record(
    question: BenchQuestion,
    arm: str,
    rep: int,
    result: AgentResult,
    *,
    complete: bool,
) -> CallRecord:
    scored = grade(question, result.answer)
    answer = result.answer
    return CallRecord(
        question_id=question.id,
        kind=question.kind,
        arm=arm,
        rep=rep,
        run_as=question.run_as,
        complete=complete,
        usage=result.usage,
        turns=result.turns,
        tool_calls=result.tool_calls,
        model_ms=result.model_ms,
        tool_ms=result.tool_ms,
        wall_ms=result.wall_ms,
        cost_usd=result.cost_usd,
        answer_eur=None if answer is None or answer.answer_eur is None else str(answer.answer_eur),
        answer_text=None if answer is None else answer.answer_text,
        sources=() if answer is None else answer.sources,
        correct=scored.correct if complete else None,
        grading=scored.rule,
        stop_reason=result.stop_reason,
        error=result.error,
    )


@dataclass(frozen=True)
class LiveRun:
    records: list[CallRecord]
    stopped: bool
    stop_reason: str | None


def run_live(
    *,
    client: ModelClient,
    model: str,
    budget: EvalBudget,
    questions: Sequence[BenchQuestion],
    reps: int,
    raw: ToolRuntime,
    ontology_for: Callable[[BenchQuestion], ToolRuntime],
    clock: Callable[[], float] = time.perf_counter,
) -> LiveRun:
    """Every question through both arms, `reps` times, interleaved so that the arms see the same
    model conditions. The first call the budget refuses ends the run; its record is kept, marked
    incomplete, and the records before it stay."""
    records: list[CallRecord] = []
    for rep in range(1, reps + 1):
        for question in questions:
            for arm in ARMS:
                runtime = raw if arm == "raw" else ontology_for(question)
                result = run_agent(
                    client=client,
                    model=model,
                    question=question.text,
                    runtime=runtime,
                    budget=budget,
                    clock=clock,
                )
                halted = result.error == STOP_BUDGET
                records.append(make_record(question, arm, rep, result, complete=not halted))
                if halted:
                    return LiveRun(records=records, stopped=True, stop_reason=STOP_BUDGET)
    return LiveRun(records=records, stopped=False, stop_reason=None)


def surface_lines(rows: Sequence[Sequence[Any]]) -> list[str]:
    """One line per visible column: schema.table.column, its type, and nullable when it is."""
    return [
        f"{schema}.{table}.{column} {data_type}{' nullable' if nullable == 'YES' else ''}"
        for schema, table, column, data_type, nullable in rows
    ]


def read_surface(connection: Any) -> list[tuple[Any, ...]]:
    """Every column the login can see in the schemas arm A may read. Read-only, one statement."""
    with connection.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(f"SET LOCAL ROLE {TOOL_ROLE}")
        cur.execute(SURFACE_QUERY, (list(SCHEMAS),))
        rows: list[tuple[Any, ...]] = cur.fetchall()
    connection.rollback()
    return rows


def measured_figures(bench: Mapping[str, Any], source: str) -> dict[str, Any]:
    """The Gate 8 rows and route latencies this report quotes, read from the evidence file."""
    rows = []
    for row in bench["rows"]:
        if row["id"] in GATE8_ROWS:
            rows.append(
                {
                    "id": row["id"],
                    "change": GATE8_ROWS[row["id"]],
                    "structured_accuracy": row.get("structured_accuracy"),
                    "structured_correct": row.get("structured_correct"),
                    "structured_pairs": row.get("structured_pairs"),
                    "p50_ms": row.get("p50_ms"),
                    "p95_ms": row.get("p95_ms"),
                }
            )
    budget = bench["latency_budget"]
    routes = [
        {
            "route": route["route"],
            "n": route["n"],
            "p50_ms": route["p50_ms"],
            "p95_ms": route["p95_ms"],
            "verdict": route["verdict"],
        }
        for route in budget["routes"]
    ]
    routes.append(
        {
            "route": budget["cache_hit"]["route"],
            "n": budget["cache_hit"]["n"],
            "p50_ms": budget["cache_hit"]["p50_ms"],
            "p95_ms": budget["cache_hit"]["p95_ms"],
            "verdict": budget["cache_hit"]["verdict"],
        }
    )
    return {"source": source, "rows": rows, "routes": routes}


def static_system_text() -> str:
    """The system text the estimate and the exact count both use: the preamble, then the schema."""
    return PREAMBLE + "\n" + json.dumps(ANSWER_SCHEMA, sort_keys=True)


def raw_knowledge_text(surface: Sequence[Sequence[Any]], docs: Mapping[str, str]) -> str:
    """Arm A's knowledge as text: one line per visible column, then every docs/*.md page."""
    doc_text = "".join(f"\n\n# docs/{name}\n\n{text}" for name, text in docs.items())
    return "\n".join(surface_lines(surface)) + doc_text


def static_report(
    *,
    surface: Sequence[Sequence[Any]],
    docs: Mapping[str, str],
    metrics_text: str,
    metric_count: int,
    measured: Mapping[str, Any] | None,
    paths: Paths,
    generated_at: str,
    exact: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """The static report from its inputs. Arm A's knowledge is the visible columns and the docs;
    arm B's is the metrics catalogue. Both arms carry the same system text and output schema."""
    system_chars = len(static_system_text())
    raw_defs = raw_tool_definitions()
    onto_defs = tool_definitions()
    lines = surface_lines(surface)
    tables = {(row[0], row[1]) for row in surface}
    raw_knowledge = raw_knowledge_text(surface, docs)
    arms = [
        StaticArm(
            arm="raw",
            system_chars=system_chars,
            tool_chars=_compact_chars(raw_defs),
            knowledge_chars=len(raw_knowledge),
            knowledge_items={
                "schemas": len(SCHEMAS),
                "tables": len(tables),
                "columns": len(lines),
                "docs": len(docs),
            },
        ),
        StaticArm(
            arm="ontology",
            system_chars=system_chars,
            tool_chars=_compact_chars(onto_defs),
            knowledge_chars=len(metrics_text),
            knowledge_items={"metrics": metric_count},
        ),
    ]
    sources = {
        "questions": _repo_label(paths.questions),
        "measured": _repo_label(paths.bench_json),
        "metrics": _repo_label(paths.metrics),
        "docs": _repo_label(paths.docs) + "/*.md",
        "surface": f"information_schema.columns as role {TOOL_ROLE}, schemas " + ", ".join(SCHEMAS),
    }
    return build_static_report(
        arms,
        measured=measured,
        sources=sources,
        generated_at=generated_at,
        exact=exact,
    )


def count_sdk(settings: Settings) -> Any:
    """The Anthropic client for messages.count_tokens. Refused without a key: the estimate needs
    none, and nothing is sent until count_tokens_exact is called."""
    if settings.anthropic_api_key is None:
        raise UsageError(
            "--exact-tokens needs ANTHROPIC_API_KEY; without it the static run is an estimate"
        )
    return anthropic.Anthropic(
        api_key=settings.anthropic_api_key.get_secret_value(), timeout=60.0, max_retries=2
    )


def count_tokens_exact(
    sdk: Any,
    model: str,
    *,
    system: str,
    tools: Sequence[Mapping[str, Any]],
    knowledge: str,
) -> int:
    """The Messages API's own input count for one arm's static context: the system text, the tool
    definitions, and the knowledge as one user message. The call is free, but it is a network call,
    so only --exact-tokens makes it. An error carries its class name, never the request."""
    try:
        response = sdk.messages.count_tokens(
            model=model,
            system=system,
            tools=list(tools),
            messages=[{"role": "user", "content": knowledge}],
        )
    except anthropic.APIError as exc:
        raise ModelCallError(type(exc).__name__) from None
    return int(response.input_tokens)


def _compact_chars(definitions: Sequence[Mapping[str, Any]]) -> int:
    return len(json.dumps(list(definitions), sort_keys=True, separators=(",", ":")))


def _repo_label(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.name


def write_outputs(out: Path, stem: str, report: Mapping[str, Any], markdown: str) -> list[Path]:
    """Write `<stem>.json` and `<stem>.md` into `out`, creating it. Returns both paths."""
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / f"{stem}.json"
    md_path = out / f"{stem}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    return [json_path, md_path]


def build_live_report(
    *,
    run: LiveRun,
    budget_usd: Decimal,
    spent: Decimal,
    provider: str,
    decision: str,
    model: str,
    reps: int,
    questions: Sequence[BenchQuestion],
    started_utc: str,
) -> dict[str, Any]:
    arms = {arm: summarise([record for record in run.records if record.arm == arm]) for arm in ARMS}
    return {
        "mode": "live",
        "started_utc": started_utc,
        "provider": provider,
        "model": model,
        "decision": decision,
        "effort": EFFORT,
        "max_turns": MAX_TURNS,
        "budget_usd": str(budget_usd),
        "spent_usd": str(spent),
        "stopped": run.stopped,
        "stop_reason": run.stop_reason,
        "reps": reps,
        "questions": [question.id for question in questions],
        "grading": {"structured": STRUCTURED_RULE, "lookup": LOOKUP_RULE},
        "arms": arms,
        "comparison_ontology_vs_raw": compare(arms["raw"], arms["ontology"]),
        "records": [record.to_dict() for record in run.records],
    }


def parse_budget(raw: str) -> Decimal:
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise UsageError("--budget-usd must be a positive decimal amount in USD") from None
    if not value.is_finite() or value <= 0:
        raise UsageError("--budget-usd must be a positive decimal amount in USD")
    return value


def parse_kinds(raw: str) -> tuple[str, ...]:
    kinds = tuple(part.strip() for part in raw.split(",") if part.strip())
    unknown = [kind for kind in kinds if kind not in KINDS]
    if not kinds or unknown:
        raise UsageError(f"--questions takes a list of {', '.join(KINDS)}")
    return kinds


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ct_assistant.evals.context_bench",
        description="Agent benchmark: the raw-data arm against the ontology arm.",
    )
    parser.add_argument("--mode", choices=("static", "live"), required=True)
    parser.add_argument("--model", default=None, help="live only; defaults to CT_ASSISTANT_MODEL")
    parser.add_argument("--reps", type=int, default=1, help="live only: repetitions (default 1)")
    parser.add_argument(
        "--budget-usd",
        default=str(DEFAULT_BUDGET_USD),
        help="live only: stop before the spend would reach this (default 10)",
    )
    parser.add_argument(
        "--questions",
        default=",".join(KINDS),
        help="structured, lookup, or both separated by a comma (default both)",
    )
    parser.add_argument("--out", type=Path, default=None, help="output directory")
    parser.add_argument(
        "--exact-tokens",
        action="store_true",
        help="static only: count tokens with messages.count_tokens (a network call, needs a key)",
    )
    return parser


def run_static_mode(
    paths: Paths, *, generated_at: str, exact_tokens: bool = False
) -> dict[str, Any]:
    """The static report, written to the output directory. It reads the local database only,
    unless exact_tokens asks for the messages.count_tokens counts, which are network calls."""
    settings = Settings.from_env(dataplane_settings())
    sdk = count_sdk(settings) if exact_tokens else None
    connection = psycopg.connect(**settings.app_connect_kwargs())
    try:
        surface = read_surface(connection)
    finally:
        connection.close()
    docs = {path.name: path.read_text(encoding="utf-8") for path in sorted(paths.docs.glob("*.md"))}
    measured = measured_figures(
        json.loads(paths.bench_json.read_text(encoding="utf-8")),
        _repo_label(paths.bench_json),
    )
    metrics_text = paths.metrics.read_text(encoding="utf-8")
    exact: dict[str, int] | None = None
    if sdk is not None:
        system = static_system_text()
        exact = {
            "raw": count_tokens_exact(
                sdk,
                settings.model,
                system=system,
                tools=raw_tool_definitions(),
                knowledge=raw_knowledge_text(surface, docs),
            ),
            "ontology": count_tokens_exact(
                sdk,
                settings.model,
                system=system,
                tools=tool_definitions(),
                knowledge=metrics_text,
            ),
        }
    report = static_report(
        surface=surface,
        docs=docs,
        metrics_text=metrics_text,
        metric_count=len(load_catalog()),
        measured=measured,
        paths=paths,
        generated_at=generated_at,
        exact=exact,
    )
    write_outputs(paths.out, "static", report, render_static_markdown(report))
    return report


def run_live_mode(
    args: argparse.Namespace,
    environ: Mapping[str, str],
    paths: Paths,
    *,
    started: datetime,
) -> int:
    settings = Settings.from_env(environ)
    if args.model:
        settings = replace(settings, model=str(args.model))
    if args.reps < 1:
        raise UsageError("--reps must be at least 1")
    kinds = parse_kinds(args.questions)
    budget_usd = parse_budget(args.budget_usd)
    budget = EvalBudget(budget_usd)
    questions = load_questions(paths.questions, kinds)
    client, decision = select_client(settings)
    kwargs = settings.app_connect_kwargs()
    raw = RawTools(lambda: psycopg.connect(**kwargs))
    service = open_knowledge_service(environ)
    users = load_users()

    def ontology_for(question: BenchQuestion) -> ToolRuntime:
        return OntologyTools(service, scope_for(question.run_as, users))

    try:
        run = run_live(
            client=client,
            model=settings.model,
            budget=budget,
            questions=questions,
            reps=args.reps,
            raw=raw,
            ontology_for=ontology_for,
        )
    finally:
        raw.close()
    report = build_live_report(
        run=run,
        budget_usd=budget_usd,
        spent=budget.spent,
        provider=decision.provider,
        decision=decision.reason,
        model=settings.model,
        reps=args.reps,
        questions=questions,
        started_utc=started.isoformat(timespec="seconds"),
    )
    stem = "live-" + started.strftime("%Y%m%dT%H%M%SZ")
    write_outputs(paths.out, stem, report, render_live_markdown(report))
    return EXIT_BUDGET if run.stopped else EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    paths: Paths | None = None,
) -> int:
    args = _parser().parse_args(argv)
    env: Mapping[str, str] = os.environ if environ is None else environ
    where = default_paths() if paths is None else paths
    if args.out is not None:
        where = replace(where, out=Path(args.out))
    started = datetime.now(UTC)
    try:
        if args.mode == "static":
            if args.reps != 1:
                raise UsageError("--reps applies to live mode only")
            run_static_mode(
                where,
                generated_at=started.isoformat(timespec="seconds"),
                exact_tokens=bool(args.exact_tokens),
            )
            return EXIT_OK
        if args.exact_tokens:
            raise UsageError("--exact-tokens applies to static mode only")
        return run_live_mode(args, env, where, started=started)
    except (ConfigError, UsageError, ModelError, OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except psycopg.Error as exc:
        print(f"error: database unavailable ({type(exc).__name__})", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
