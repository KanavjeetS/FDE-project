"""Records, summaries, ratios and the reports of the agent benchmark (context_bench).

Three things are computed here and nowhere else:
- a CallRecord per (question, arm, repetition), with the usage, time, cost and grade of that call;
- the per-arm summary of a list of records, and the arm B versus arm A comparison (saving and change
  percentages, accuracy in percentage points);
- the static report: token ESTIMATES (characters divided by four, rounded up) of what each arm must
  put in front of the model, and the Gate 8 figures copied in from docs/evidence/gate8/bench.json.

Every estimate is labelled as one in the Markdown. A percentage is None when its baseline is zero or
missing, never zero, so an empty run cannot look like a result.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from ct_assistant.model.base import Usage
from ct_knowledge.bench.common import mean, percentile

COST_QUANT: Final = Decimal("0.000001")
ESTIMATE_LABEL: Final = "ESTIMATE: characters divided by 4, rounded up. Not a tokenizer count."
EXACT_LABEL: Final = "EXACT: messages.count_tokens on the system text, tools and knowledge"
CHARS_PER_TOKEN: Final = 4
ARM_LABELS: Final[Mapping[str, str]] = {
    "raw": "A: raw data and docs",
    "ontology": "B: ontology tools",
}


@dataclass(frozen=True)
class CallRecord:
    """One question through one arm in one repetition. `complete` is False when the budget stopped
    the call (it is kept, and it is left out of the summaries)."""

    question_id: str
    kind: str
    arm: str
    rep: int
    run_as: str
    complete: bool
    usage: Usage
    turns: int
    tool_calls: Mapping[str, int]
    model_ms: float
    tool_ms: float
    wall_ms: float
    cost_usd: Decimal
    answer_eur: str | None
    answer_text: str | None
    sources: tuple[str, ...]
    correct: bool | None
    grading: str
    stop_reason: str | None
    error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "kind": self.kind,
            "arm": self.arm,
            "rep": self.rep,
            "run_as": self.run_as,
            "complete": self.complete,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "cache_creation_input_tokens": self.usage.cache_creation_input_tokens,
            "cache_read_input_tokens": self.usage.cache_read_input_tokens,
            "turns": self.turns,
            "tool_calls": dict(self.tool_calls),
            "model_ms": self.model_ms,
            "tool_ms": self.tool_ms,
            "wall_ms": self.wall_ms,
            "cost_usd": str(self.cost_usd.quantize(COST_QUANT)),
            "answer_eur": self.answer_eur,
            "answer_text": self.answer_text,
            "sources": list(self.sources),
            "correct": self.correct,
            "grading": self.grading,
            "stop_reason": self.stop_reason,
            "error": self.error,
        }


def summarise(records: Sequence[CallRecord]) -> dict[str, Any]:
    """Totals, means and latency percentiles over the complete calls of one arm."""
    done = [record for record in records if record.complete]
    graded = [record for record in done if record.correct is not None]
    right = [record for record in graded if record.correct]
    usage = [record.usage for record in done]
    input_tokens = sum(u.input_tokens for u in usage)
    output_tokens = sum(u.output_tokens for u in usage)
    creation = sum(u.cache_creation_input_tokens for u in usage)
    cache_read = sum(u.cache_read_input_tokens for u in usage)
    prompt = input_tokens + creation + cache_read
    cost = sum((record.cost_usd for record in done), Decimal("0"))
    calls: Counter[str] = Counter()
    for record in done:
        calls.update(record.tool_calls)
    walls = [record.wall_ms for record in done]
    per_prompt = mean([float(record.usage.prompt_tokens()) for record in done])
    per_output = mean([float(record.usage.output_tokens) for record in done])
    per_total = None if per_prompt is None or per_output is None else per_prompt + per_output
    return {
        "calls": len(records),
        "complete": len(done),
        "graded": len(graded),
        "correct": len(right),
        "accuracy": None if not graded else round(len(right) / len(graded), 4),
        "tokens": {
            "input": input_tokens,
            "output": output_tokens,
            "cache_creation": creation,
            "cache_read": cache_read,
            "prompt": prompt,
            "total": prompt + output_tokens,
        },
        "turns": sum(record.turns for record in done),
        "tool_calls": dict(sorted(calls.items())),
        "cost_usd": str(cost.quantize(COST_QUANT)),
        "per_call": {
            "prompt_tokens": per_prompt,
            "output_tokens": per_output,
            "total_tokens": per_total,
            "turns": mean([float(record.turns) for record in done]),
            "tool_calls": mean([float(sum(record.tool_calls.values())) for record in done]),
            "cost_usd": mean([float(record.cost_usd) for record in done]),
        },
        "latency_ms": {
            "wall_p50": percentile(walls, 50),
            "wall_p95": percentile(walls, 95),
            "wall_mean": mean(walls),
            "model_mean": mean([record.model_ms for record in done]),
            "tool_mean": mean([record.tool_ms for record in done]),
        },
        "errors": dict(sorted(Counter(r.error for r in done if r.error).items())),
    }


def saving_pct(baseline: float | None, candidate: float | None) -> float | None:
    """How much smaller the candidate is, as a percentage of the baseline. Negative when larger."""
    if baseline is None or candidate is None or baseline == 0:
        return None
    return round((baseline - candidate) / baseline * 100, 1)


def change_pct(baseline: float | None, candidate: float | None) -> float | None:
    """How much the candidate differs from the baseline, as a percentage. Negative is lower."""
    if baseline is None or candidate is None or baseline == 0:
        return None
    return round((candidate - baseline) / baseline * 100, 1)


def accuracy_delta_pp(baseline: float | None, candidate: float | None) -> float | None:
    """The accuracy difference in percentage points (candidate minus baseline)."""
    if baseline is None or candidate is None:
        return None
    return round((candidate - baseline) * 100, 2)


def compare(raw: Mapping[str, Any], ontology: Mapping[str, Any]) -> dict[str, Any]:
    """Arm B against arm A: savings are positive when B uses less, changes negative when B is
    faster or cheaper, and the accuracy delta is positive when B is more accurate."""
    raw_call = raw["per_call"]
    onto_call = ontology["per_call"]
    raw_lat = raw["latency_ms"]
    onto_lat = ontology["latency_ms"]
    return {
        "prompt_tokens_per_call_saved_pct": saving_pct(
            raw_call["prompt_tokens"], onto_call["prompt_tokens"]
        ),
        "output_tokens_per_call_saved_pct": saving_pct(
            raw_call["output_tokens"], onto_call["output_tokens"]
        ),
        "total_tokens_per_call_saved_pct": saving_pct(
            raw_call["total_tokens"], onto_call["total_tokens"]
        ),
        "cost_per_call_saved_pct": saving_pct(raw_call["cost_usd"], onto_call["cost_usd"]),
        "wall_p50_change_pct": change_pct(raw_lat["wall_p50"], onto_lat["wall_p50"]),
        "wall_p95_change_pct": change_pct(raw_lat["wall_p95"], onto_lat["wall_p95"]),
        "wall_mean_change_pct": change_pct(raw_lat["wall_mean"], onto_lat["wall_mean"]),
        "accuracy_delta_pp": accuracy_delta_pp(raw["accuracy"], ontology["accuracy"]),
    }


def static_estimate(chars: int) -> int:
    """Characters to tokens, as an estimate: divide by four and round up."""
    return -(-chars // CHARS_PER_TOKEN)


@dataclass(frozen=True)
class StaticArm:
    """What one arm must put in front of the model before it can answer, in characters.
    `knowledge_chars` is the knowledge it has to learn: the arm's schema and docs (A) or its
    metrics catalogue (B). `knowledge_items` counts what that text describes."""

    arm: str
    system_chars: int
    tool_chars: int
    knowledge_chars: int
    knowledge_items: Mapping[str, int]

    @property
    def total_chars(self) -> int:
        return self.system_chars + self.tool_chars + self.knowledge_chars

    def to_dict(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "label": ARM_LABELS.get(self.arm, self.arm),
            "characters": {
                "system_and_output_schema": self.system_chars,
                "tool_definitions": self.tool_chars,
                "knowledge": self.knowledge_chars,
                "total": self.total_chars,
            },
            "estimated_tokens": {
                "system_and_output_schema": static_estimate(self.system_chars),
                "tool_definitions": static_estimate(self.tool_chars),
                "knowledge": static_estimate(self.knowledge_chars),
                "total": static_estimate(self.total_chars),
            },
            "knowledge_items": dict(self.knowledge_items),
        }


def build_static_report(
    arms: Sequence[StaticArm],
    *,
    measured: Mapping[str, Any] | None,
    sources: Mapping[str, str],
    generated_at: str,
    exact: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """The static report as a dict: per-arm sizes, the arm B versus arm A ratios, the copied
    Gate 8 figures, and, when they were counted, the exact input tokens per arm. `arms` must hold
    one arm "raw" and one arm "ontology"."""
    by_arm = {arm.arm: arm for arm in arms}
    raw = by_arm["raw"]
    onto = by_arm["ontology"]
    raw_tokens = static_estimate(raw.total_chars)
    onto_tokens = static_estimate(onto.total_chars)
    exact_block: dict[str, Any] | None = None
    if exact is not None:
        exact_block = {
            "method": EXACT_LABEL,
            "raw": exact["raw"],
            "ontology": exact["ontology"],
            "total_saved_pct": saving_pct(exact["raw"], exact["ontology"]),
        }
    return {
        "exact_tokens": exact_block,
        "mode": "static",
        "generated_at": generated_at,
        "token_method": ESTIMATE_LABEL,
        "arms": [arm.to_dict() for arm in arms],
        "ratios_ontology_vs_raw": {
            "total_estimated_tokens_saved_pct": saving_pct(raw_tokens, onto_tokens),
            "total_characters_saved_pct": saving_pct(raw.total_chars, onto.total_chars),
            "knowledge_estimated_tokens_saved_pct": saving_pct(
                static_estimate(raw.knowledge_chars), static_estimate(onto.knowledge_chars)
            ),
            "tool_definition_estimated_tokens_saved_pct": saving_pct(
                static_estimate(raw.tool_chars), static_estimate(onto.tool_chars)
            ),
        },
        "measured_gate8": dict(measured) if measured is not None else None,
        "sources": dict(sources),
        "notes": [
            "Static sizes are what each arm must read in order to answer, not what a live run "
            "spends. The live run measures the tokens actually sent.",
            "Arm A's knowledge is every visible column in raw, stg, ont, ops and feat plus every "
            "docs/*.md page, so its size is an upper bound on what a raw agent would read.",
            "Gate 8 figures are copied from docs/evidence/gate8/bench.json. Its B0 row is a naive "
            "vector baseline over documents, not this arm A, and its route latencies are measured "
            "through the HTTP server, not in process.",
        ],
    }


def _cell(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def render_static_markdown(report: Mapping[str, Any]) -> str:
    lines = [
        "# Agent benchmark: static context sizes",
        "",
        f"Generated {report['generated_at']}. {report['token_method']}",
        "",
        "## Size per arm",
        "",
        "| Arm | System and schema (est. tokens) | Tool definitions (est. tokens) | "
        "Knowledge (est. tokens) | Total (est. tokens) | Total characters |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm in report["arms"]:
        est = arm["estimated_tokens"]
        chars = arm["characters"]
        lines.append(
            f"| {arm['label']} | {_cell(est['system_and_output_schema'])} | "
            f"{_cell(est['tool_definitions'])} | {_cell(est['knowledge'])} | "
            f"{_cell(est['total'])} | {_cell(chars['total'])} |"
        )
    ratios = report["ratios_ontology_vs_raw"]
    lines += [
        "",
        "## Ontology against raw (positive means the ontology arm is smaller)",
        "",
        "| Measure | Saved |",
        "| --- | ---: |",
        f"| Total estimated tokens | {_pct(ratios['total_estimated_tokens_saved_pct'])} |",
        f"| Total characters | {_pct(ratios['total_characters_saved_pct'])} |",
        f"| Knowledge to learn | {_pct(ratios['knowledge_estimated_tokens_saved_pct'])} |",
        f"| Tool definitions | {_pct(ratios['tool_definition_estimated_tokens_saved_pct'])} |",
        "",
    ]
    exact = report.get("exact_tokens")
    if exact is not None:
        lines += [
            "## Exact input tokens (messages.count_tokens)",
            "",
            "| Arm | Exact input tokens |",
            "| --- | ---: |",
            f"| {ARM_LABELS['raw']} | {exact['raw']:,} |",
            f"| {ARM_LABELS['ontology']} | {exact['ontology']:,} |",
            "",
            f"Saved by the ontology arm: {_pct(exact['total_saved_pct'])}. {exact['method']}.",
            "",
        ]
    measured = report.get("measured_gate8")
    if measured is not None:
        lines += _render_measured(measured)
    lines += ["## Notes", ""]
    lines += [f"- {note}" for note in report["notes"]]
    lines += ["", "Sources:", ""]
    lines += [f"- {name}: {path}" for name, path in report["sources"].items()]
    return "\n".join(lines) + "\n"


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.1f} %"


def _pp(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.2f} pp"


def _render_measured(measured: Mapping[str, Any]) -> list[str]:
    lines = [
        "## Gate 8 figures (copied, not measured by this run)",
        "",
        "| Row | Structured accuracy | p50 ms | p95 ms | What it is |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for row in measured["rows"]:
        lines.append(
            f"| {row['id']} | {_cell(row['structured_accuracy'])} | {_cell(row['p50_ms'])} | "
            f"{_cell(row['p95_ms'])} | {row['change']} |"
        )
    lines += [
        "",
        "| Route | Calls | p50 ms | p95 ms | Verdict |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for route in measured["routes"]:
        lines.append(
            f"| {route['route']} | {_cell(route['n'])} | {_cell(route['p50_ms'])} | "
            f"{_cell(route['p95_ms'])} | {route['verdict']} |"
        )
    lines.append("")
    return lines


def render_live_markdown(report: Mapping[str, Any]) -> str:
    lines = [
        "# Agent benchmark: live run",
        "",
        f"Started {report['started_utc']} with {report['provider']} / {report['model']}. "
        f"Budget {report['budget_usd']} USD, spent {report['spent_usd']} USD.",
        "",
    ]
    if report["stopped"]:
        lines += [
            f"**Stopped early: {report['stop_reason']}.** The results below are partial and "
            "the incomplete call is left out of the summaries.",
            "",
        ]
    lines += [
        "## Per arm",
        "",
        "| Arm | Calls | Accuracy | Mean prompt tokens | Mean output tokens | Mean turns | "
        "Mean cost USD | p50 wall ms | p95 wall ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for arm, summary in report["arms"].items():
        call = summary["per_call"]
        lat = summary["latency_ms"]
        lines.append(
            f"| {ARM_LABELS.get(arm, arm)} | {summary['complete']} | "
            f"{_cell(summary['accuracy'])} | "
            f"{_cell(call['prompt_tokens'])} | {_cell(call['output_tokens'])} | "
            f"{_cell(call['turns'])} | {_cell(call['cost_usd'])} | {_cell(lat['wall_p50'])} | "
            f"{_cell(lat['wall_p95'])} |"
        )
    comparison = report["comparison_ontology_vs_raw"]
    lines += [
        "",
        "## Ontology against raw (saving is positive when the ontology arm is smaller)",
        "",
        "| Measure | Value |",
        "| --- | ---: |",
    ]
    for key, value in comparison.items():
        if key.endswith("_pp"):
            shown = _pp(value)
        elif key.endswith("_pct"):
            shown = _pct(value)
        else:
            shown = _cell(value)
        lines.append(f"| {key} | {shown} |")
    lines += [
        "",
        "## Calls",
        "",
        "| Question | Arm | Rep | Prompt tokens | Output tokens | Turns | Tool calls | "
        "Cost USD | Wall ms | Answer EUR | Correct | Stop |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for call in report["records"]:
        prompt = (
            call["input_tokens"]
            + call["cache_creation_input_tokens"]
            + call["cache_read_input_tokens"]
        )
        lines.append(
            f"| {call['question_id']} | {call['arm']} | {call['rep']} | {prompt:,} | "
            f"{call['output_tokens']:,} | {call['turns']} | {sum(call['tool_calls'].values())} | "
            f"{call['cost_usd']} | {_cell(call['wall_ms'])} | {call['answer_eur'] or 'n/a'} | "
            f"{_cell(call['correct'])} | {call['error'] or call['stop_reason'] or ''} |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"
