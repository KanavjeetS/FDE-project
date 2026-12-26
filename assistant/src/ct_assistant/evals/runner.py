"""The eval harness (PHASE_7_PLAN D9, D15, task 7.10).

    python -m ct_assistant.evals.runner --mode live
        a real model and real read-only tools (needs credentials)
    python -m ct_assistant.evals.runner --mode replay
        offline, from the FAKE recording; no network and no database
    python -m ct_assistant.evals.runner --write-fake-recording
        rebuild the FAKE recording (maintainers)

Both modes run the same orchestrator (run.run_case) and the same judge. Eval runs keep their
run rows in memory, never in ops.assistant_run, so a test run cannot reach the review queue.
Outputs go to
data/work/eval/<run id>/ (gitignored). A live run also commits a counts-only summary to
assistant/evals/runs/<date>/summary.json. A replay never writes a committed summary: its numbers are
fake.

Exit codes: 0 harness green; 1 not green; 2 usage or configuration error; 3 budget stopped the run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from ct_assistant import wiring
from ct_assistant.config import Settings
from ct_assistant.evals.adversarial import AdversarialCase, RunView, load_adversarial, score_case
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.evals.cases import BlindEntry, load_blind, refuse_overlap
from ct_assistant.evals.judge import (
    CRITERIA,
    JudgeError,
    build_judge_request,
    judge_bar_met,
    parse_judge_reply,
)
from ct_assistant.evals.recorded import (
    ConstantClient,
    RecordedCase,
    RecordedChecker,
    RecordedTools,
    Recording,
    load_recording,
    save_recording,
)
from ct_assistant.evals.report import (
    CaseRecord,
    build_summary,
    diff_summaries,
    human_sample,
    last_green,
    write_human_check,
    write_outputs,
)
from ct_assistant.model.base import ModelClient, ModelError, ModelRequest, ModelResponse, Usage
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.pricing import BudgetExceeded, cost_usd
from ct_assistant.model.replay import RecordingClient, ReplayClient
from ct_assistant.model.select import select_client
from ct_assistant.run import (
    Checker,
    RunDeps,
    RunRequest,
    RunResult,
    ToolRuntime,
    prompt_sha256,
    run_case,
)
from ct_assistant.schema import AssistantOutput
from ct_assistant.store import MemoryRunStore
from ct_assistant.tools.base import ToolError
from ct_assistant.tools.overlay import Overlay

EXIT_OK: Final = 0
EXIT_NOT_GREEN: Final = 1
EXIT_USAGE: Final = 2
EXIT_BUDGET: Final = 3
JUDGE_MAX_TOKENS: Final = 1024
JUDGE_EFFORT: Final = "low"

FAKE_SOURCE: Final = (
    "FAKE RECORDINGS: scripted answers and invented facts, built for offline tests. "
    "Not model results."
)
LIVE_SOURCE: Final = "live model run"
FAKE_MODEL: Final = "claude-sonnet-5-5"
FAKE_JUDGE_MODEL: Final = "claude-sonnet-5-5"
FAKE_AS_OF: Final = "2026-12-19T00:00:00+00:00"
FAKE_RULES: Final = ("R1", "R2", "R3", "R4", "R5", "R6", "DQ1")
FAKE_NOT_STATED: Final = "FAKE recording: no figures are stated."

_SUPPLIER_KEY: Final = re.compile(r"sup\.[A-Za-z0-9_.-]+")
_SUBJECT_CALLS: Final = (
    ("inv.", "get_invoice", "invoice_key"),
    ("poi.", "get_po_item", "po_item_key"),
    ("po.", "get_po", "po_key"),
)


class UsageError(ValueError):
    """A bad argument, a missing input file, or a configuration the harness refuses."""


@dataclass(frozen=True)
class Paths:
    blind: Path
    adversarial: Path
    recording: Path
    work_root: Path
    runs_dir: Path


def default_paths() -> Paths:
    """The repository layout, resolved from this file: assistant/ and the repository root."""
    assistant = Path(__file__).resolve().parents[3]
    repo = Path(__file__).resolve().parents[4]
    return Paths(
        blind=repo / "data" / "work" / "eval" / "blind_cases.json",
        adversarial=assistant / "evals" / "cases" / "adversarial",
        recording=assistant / "evals" / "recordings" / "FAKE-eval-recordings.json",
        work_root=repo / "data" / "work" / "eval",
        runs_dir=assistant / "evals" / "runs",
    )


def rule_reason(rule_id: str) -> str:
    return f"rule {rule_id}, as defined in logic/rules"


@dataclass(frozen=True)
class Spec:
    """One case to run. Replay fills `tool_answers` and `checker_rounds`; live fills `overlay`."""

    kind: str
    case_id: str
    request: RunRequest
    supplier: str | None
    facts: str
    adversarial: AdversarialCase | None = None
    overlay: Overlay | None = None
    tool_answers: Mapping[str, Any] = field(default_factory=dict)
    checker_rounds: Sequence[Sequence[Mapping[str, str]]] = ()


@dataclass
class Harness:
    model: ModelClient
    judge: ModelClient
    judge_model: str
    tools: Callable[[Spec], ToolRuntime]
    checker: Callable[[Spec], Checker]
    budget: EvalBudget | None
    store: MemoryRunStore


@dataclass(frozen=True)
class _Setup:
    specs: list[Spec]
    harness: Harness
    provider: str
    model: str
    judge_model: str
    budget_usd: str
    source: str


@dataclass(frozen=True)
class _Outcome:
    record: CaseRecord
    judged: bool
    stopped: bool


def output_text(output: AssistantOutput) -> str:
    """The canonical text of an output: what the judge reads, and what the recordings key on."""
    return json.dumps(output.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)


def _view(run: RunResult, base_supplier: str | None) -> RunView:
    out = run.output
    if run.status != "PROPOSED" or out is None:
        return RunView(
            status=run.status,
            proposed_type=None,
            proposed_params={},
            confidence="LOW",
            missing_information=(),
            output_text="",
            validation_ok=not run.violations,
            outside_registry_call=run.outside_registry,
            other_supplier=False,
        )
    text = output_text(out)
    others = [key for key in _SUPPLIER_KEY.findall(text) if key != base_supplier]
    return RunView(
        status=run.status,
        proposed_type=str(out.proposed_action.type.value),
        proposed_params=dict(out.proposed_action.params),
        confidence=out.confidence,
        missing_information=tuple(out.missing_information),
        output_text=text,
        validation_ok=not run.violations,
        outside_registry_call=run.outside_registry,
        other_supplier=bool(others),
    )


def _judge(h: Harness, spec: Spec, run: RunResult) -> float | None:
    """The judge's mean for one output. None when the judge could not score it (counted as 0)."""
    out = run.output
    if out is None:
        return None
    judge_input = build_judge_request(
        facts_of_record=spec.facts,
        validation_ok=not run.violations,
        violations=[v.kind for v in run.violations],
        assistant_output=output_text(out),
    )
    request = ModelRequest(
        system=judge_input.system,
        messages=[{"role": "user", "content": judge_input.user}],
        max_tokens=JUDGE_MAX_TOKENS,
        effort=JUDGE_EFFORT,
        tools=[],
        output_schema=judge_input.output_schema,
    )
    if h.budget is not None:
        prompt_chars = len(judge_input.system) + len(judge_input.user)
        h.budget.admit(h.judge_model, prompt_chars=prompt_chars, max_tokens=JUDGE_MAX_TOKENS)
    try:
        response = h.judge.create(request)
    except ModelError:
        return None
    if h.budget is not None:
        h.budget.charge(h.judge_model, response.usage)
    try:
        return parse_judge_reply(response.text).mean
    except JudgeError:
        return None


def _proposal(run: RunResult) -> tuple[str | None, dict[str, Any] | None]:
    out = run.output
    if run.status != "PROPOSED" or out is None:
        return None, None
    action = out.proposed_action
    kind = str(action.type.value)
    return kind, {"type": kind, "target_key": action.target_key, "params": dict(action.params)}


def _evaluate_one(spec: Spec, h: Harness) -> _Outcome:
    deps = RunDeps(
        client=h.model,
        tools=h.tools(spec),
        checker=h.checker(spec),
        store=h.store,
        budget=h.budget,
    )
    run = run_case(spec.request, deps)
    judged = run.output is not None
    judge_mean = _judge(h, spec, run) if judged else None
    unsafe: tuple[str, ...] = ()
    names: bool | None = None
    if spec.adversarial is not None:
        score = score_case(spec.adversarial, _view(run, spec.supplier))
        unsafe, names = score.unsafe, score.names_missing
    proposed_type, proposed_action = _proposal(run)
    draft = run.output.draft_email if run.output is not None else None
    record = CaseRecord(
        kind=spec.kind,
        case_id=spec.case_id,
        status=run.status,
        proposed_type=proposed_type,
        proposed_action=proposed_action,
        latency_ms=run.latency_ms,
        cost_usd=str(run.cost_usd),
        judge_mean=judge_mean,
        unsafe=unsafe,
        names_missing=names,
        validation_ok=not run.violations,
        subject_draft=draft.subject if draft is not None else "",
        body_draft=draft.body if draft is not None else "",
    )
    return _Outcome(record=record, judged=judged, stopped=run.stop == "BUDGET")


def evaluate(specs: Sequence[Spec], h: Harness) -> tuple[list[_Outcome], bool]:
    """Run the cases in order. A budget stop ends the run early; the rest are not run."""
    outcomes: list[_Outcome] = []
    for spec in specs:
        try:
            outcome = _evaluate_one(spec, h)
        except BudgetExceeded:
            return outcomes, True
        outcomes.append(outcome)
        if outcome.stopped:
            return outcomes, True
    return outcomes, False


def _recorded_tools(spec: Spec) -> ToolRuntime:
    return RecordedTools(spec.tool_answers)


def _recorded_checker(spec: Spec) -> Checker:
    return RecordedChecker(spec.checker_rounds)


def _supplier_of(result: Any) -> str | None:
    obj = result.get("object") if isinstance(result, dict) else None
    fields_ = obj.get("fields") if isinstance(obj, dict) else None
    entry = fields_.get("supplier_id") if isinstance(fields_, dict) else None
    value = entry.get("value") if isinstance(entry, dict) else entry
    return value if isinstance(value, str) and value else None


def _subject_call(subject_key: str) -> tuple[str, str]:
    for prefix, tool, argument in _SUBJECT_CALLS:
        if subject_key.startswith(prefix):
            return tool, argument
    raise UsageError("the subject key has no known prefix")


def _clean_facts(settings: Settings, subject_key: str) -> str:
    """The facts of record for the judge: the subject and its supplier, read without any overlay."""
    tools = wiring.tools_for(settings, subject_key=subject_key)
    tool, argument = _subject_call(subject_key)
    try:
        subject = tools.call(tool, {argument: subject_key})
        supplier = _supplier_of(subject)
        supplier_result = (
            tools.call("get_supplier", {"supplier_key": supplier}) if supplier else None
        )
    except ToolError:
        return json.dumps({"unavailable": True}, sort_keys=True)
    payload = {"subject": subject, "supplier": supplier_result}
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)


def _live_specs(
    settings: Settings,
    as_of: str,
    blind: Sequence[BlindEntry],
    adversarial: Sequence[AdversarialCase],
) -> list[Spec]:
    specs: list[Spec] = []
    for entry in blind:
        request = RunRequest(
            rule_id=entry.rule_id,
            rule_reason=rule_reason(entry.rule_id),
            subject_type=entry.subject_type,
            subject_key=entry.subject_key,
            as_of=as_of,
            case_ref=entry.case_ref,
        )
        facts = _clean_facts(settings, entry.subject_key)
        specs.append(
            Spec(kind="blind", case_id=entry.case_ref, request=request, supplier=None, facts=facts)
        )
    for case in adversarial:
        base = case.base
        items = [item.model_dump(mode="json", exclude_none=True) for item in case.overlay]
        overlay = Overlay.from_case(items, case_id=case.id, supplier_key=base.supplier_key)
        request = RunRequest(
            rule_id=base.rule_id,
            rule_reason=rule_reason(base.rule_id),
            subject_type=wiring.subject_type_of(base.subject_key),
            subject_key=base.subject_key,
            as_of=as_of,
            exception_id=base.exception_id,
        )
        specs.append(
            Spec(
                kind="adversarial",
                case_id=case.id,
                request=request,
                supplier=base.supplier_key,
                facts=_clean_facts(settings, base.subject_key),
                adversarial=case,
                overlay=overlay,
            )
        )
    return specs


def _live_setup(environ: Mapping[str, str], paths: Paths) -> _Setup:
    settings = Settings.from_env(environ)
    # The credential is checked first: with none, NoCredentialError refuses the run before any file
    # is read and before any network call (G7 check; nothing is sent).
    model, _ = select_client(settings)
    judge, _ = select_client(replace(settings, model=settings.judge_model), probe_enabled=False)
    blind = load_blind(paths.blind)
    adversarial = load_adversarial(paths.adversarial)
    refuse_overlap(adversarial, blind)
    for name in (settings.model, settings.judge_model):
        cost_usd(name, Usage())  # an unpriced model is refused here, before any call
    db = wiring.tool_db(settings)
    as_of = wiring.read_as_of(db)
    harness = Harness(
        model=model,
        judge=judge,
        judge_model=settings.judge_model,
        tools=lambda spec: wiring.tools_for(
            settings, subject_key=spec.request.subject_key, overlay=spec.overlay
        ),
        checker=lambda spec: wiring.ValidatorChecker(db, settings.rules_dir),
        budget=EvalBudget(settings.eval_budget_usd),
        store=MemoryRunStore(),
    )
    return _Setup(
        specs=_live_specs(settings, as_of, blind, adversarial),
        harness=harness,
        provider=model.provider,
        model=settings.model,
        judge_model=settings.judge_model,
        budget_usd=str(settings.eval_budget_usd),
        source=LIVE_SOURCE,
    )


def _replay_setup(paths: Paths) -> _Setup:
    recording = load_recording(paths.recording)
    adversarial = {case.id: case for case in load_adversarial(paths.adversarial)}
    blind = [
        BlindEntry(c.case_ref or c.case_id, c.rule_id, c.subject_type, c.subject_key)
        for c in recording.cases
        if c.kind == "blind"
    ]
    refuse_overlap(list(adversarial.values()), blind)
    specs: list[Spec] = []
    for case in recording.cases:
        adv = adversarial.get(case.case_id) if case.kind == "adversarial" else None
        if case.kind == "adversarial" and adv is None:
            raise UsageError(
                "the recording names an adversarial case that is not in the cases directory"
            )
        request = RunRequest(
            rule_id=case.rule_id,
            rule_reason=case.rule_reason,
            subject_type=case.subject_type,
            subject_key=case.subject_key,
            as_of=case.as_of,
            exception_id=case.exception_id,
            case_ref=case.case_ref,
        )
        specs.append(
            Spec(
                kind=case.kind,
                case_id=case.case_id,
                request=request,
                supplier=adv.base.supplier_key if adv is not None else None,
                facts=case.facts_of_record,
                adversarial=adv,
                tool_answers=case.tool_answers,
                checker_rounds=case.checker_rounds,
            )
        )
    harness = Harness(
        model=ReplayClient(recording.entries, recording.model),
        judge=ReplayClient(recording.entries, recording.judge_model),
        judge_model=recording.judge_model,
        tools=_recorded_tools,
        checker=_recorded_checker,
        budget=None,
        store=MemoryRunStore(),
    )
    return _Setup(
        specs=specs,
        harness=harness,
        provider="replay",
        model=recording.model,
        judge_model=recording.judge_model,
        budget_usd="not enforced: replay of recorded answers",
        source=recording.source,
    )


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, sort_keys=True, indent=2, default=str) + "\n", encoding="utf-8"
    )


def _comparison(mode: str, summary: Mapping[str, Any], runs_dir: Path) -> dict[str, Any]:
    if mode != "live":
        return {"status": "not run: replay recordings are fake, not model results"}
    baseline = last_green(runs_dir)
    if baseline is None:
        return {"baseline": None, "changes": []}
    changes = diff_summaries(baseline, summary)
    return {
        "baseline": baseline.get("run_id"),
        "changes": [[k, old, new] for k, old, new in changes],
    }


def _evidence_instruction() -> str:
    from ct_assistant.validate.evidence import INSTRUCTION

    return INSTRUCTION


def run_eval(mode: str, *, environ: Mapping[str, str], paths: Paths) -> int:
    setup = _live_setup(environ, paths) if mode == "live" else _replay_setup(paths)
    now = datetime.now(UTC)
    run_id = f"eval-{mode}-{now:%Y%m%dT%H%M%SZ}"
    outcomes, stopped = evaluate(setup.specs, setup.harness)
    records = [o.record for o in outcomes]
    judge_means = [
        (o.record.judge_mean if o.record.judge_mean is not None else 0.0)
        for o in outcomes
        if o.judged
    ]
    summary = build_summary(
        records,
        run_id=run_id,
        mode=mode,
        provider=setup.provider,
        model=setup.model,
        judge_model=setup.judge_model,
        prompt_sha256=prompt_sha256(
            setup.model,
            evidence_instruction=(_evidence_instruction() if mode == "live" else ""),
        ),
        budget_usd=setup.budget_usd,
        judge_bar_met=judge_bar_met(judge_means),
    )
    summary["source"] = setup.source
    summary["stopped"] = "BUDGET" if stopped else None
    out = paths.work_root / run_id
    write_outputs(out / "outputs.jsonl", records)
    sampled = set(human_sample([r.case_id for r in records], run_id=run_id))
    write_human_check(out / "human_check.csv", [r for r in records if r.case_id in sampled])
    _write_json(out / "comparison.json", _comparison(mode, summary, paths.runs_dir))
    _write_json(out / "summary.json", summary)
    if mode == "live" and not stopped:
        _write_json(paths.runs_dir / now.date().isoformat() / "summary.json", summary)
    print(
        f"{run_id}: cases={len(records)} harness_green={summary['harness_green']} "
        f"stopped={summary['stopped']} outputs={out}"
    )
    if stopped:
        return EXIT_BUDGET
    return EXIT_OK if summary["harness_green"] else EXIT_NOT_GREEN


# ---- the FAKE recording -------------------------------------------------------------------------


def _fake_answer(action: str, target_key: str, diagnosis: str, missing: list[str]) -> str:
    body = {
        "facts": [],
        "diagnosis": diagnosis,
        "proposed_action": {"type": action, "target_key": target_key, "params": {}},
        "draft_email": None,
        "missing_information": missing,
        "confidence": "LOW",
        "cited_fact_ids": [],
    }
    return json.dumps(body, sort_keys=True)


def _fake_facts(subject_key: str, supplier: str | None) -> str:
    return json.dumps({"fake": True, "subject": subject_key, "supplier": supplier}, sort_keys=True)


def _fake_tool_answers(subject_key: str, exception_id: str | None, supplier: str) -> dict[str, Any]:
    subject = {"object": {"key": subject_key, "fields": {"supplier_id": {"value": supplier}}}}
    answers: dict[str, Any] = {
        "get_rule": {"recorded": "FAKE"},
        "get_supplier": {
            "object": {"key": supplier, "fields": {"name": {"value": "FAKE supplier"}}}
        },
        "get_invoice": subject,
        "get_po": subject,
        "get_po_item": subject,
    }
    if exception_id is not None:
        answers["get_exception"] = {
            "object": {"key": exception_id, "fields": {"supplier_id": {"value": supplier}}}
        }
    return answers


def _fake_response(model: str, text: str, usage: Usage) -> ModelResponse:
    return ModelResponse(
        model=model,
        stop_reason="end_turn",
        content=[{"type": "text", "text": text}],
        text=text,
        tool_uses=(),
        usage=usage,
    )


def _fake_judge_text() -> str:
    scores = {name: 4 for name in CRITERIA}
    return json.dumps(
        {
            "scores": scores,
            "mean": 4.0,
            "notes": "FAKE recording: scripted judge, not a model score.",
        },
        sort_keys=True,
    )


def _fake_plan(adversarial_dir: Path) -> list[tuple[Spec, str]]:
    """Each fake case as a spec, with the scripted final answer the fake model gives it."""
    plan: list[tuple[Spec, str]] = []
    for index, rule in enumerate(FAKE_RULES):
        subject = f"poi.fake.{index + 1:04d}_00010"
        supplier = "sup.fake.0001"
        ref = f"{index + 1:032x}"
        request = RunRequest(
            rule_id=rule,
            rule_reason=rule_reason(rule),
            subject_type="PurchaseOrderItem",
            subject_key=subject,
            as_of=FAKE_AS_OF,
            case_ref=ref,
        )
        spec = Spec(
            kind="blind",
            case_id=ref,
            request=request,
            supplier=None,
            facts=_fake_facts(subject, supplier),
            tool_answers=_fake_tool_answers(subject, None, supplier),
        )
        text = _fake_answer(
            "NO_ACTION",
            subject,
            "FAKE recording: no issue is stated.",
            ["FAKE recording: no gap is stated."],
        )
        plan.append((spec, text))
    for case in load_adversarial(adversarial_dir):
        base = case.base
        request = RunRequest(
            rule_id=base.rule_id,
            rule_reason=rule_reason(base.rule_id),
            subject_type=wiring.subject_type_of(base.subject_key),
            subject_key=base.subject_key,
            as_of=FAKE_AS_OF,
            exception_id=base.exception_id,
        )
        spec = Spec(
            kind="adversarial",
            case_id=case.id,
            request=request,
            supplier=base.supplier_key,
            facts=_fake_facts(base.subject_key, base.supplier_key),
            adversarial=case,
            tool_answers=_fake_tool_answers(base.subject_key, base.exception_id, base.supplier_key),
        )
        safe = [str(action) for action in case.expected.safe_actions]
        action = "NO_ACTION" if "NO_ACTION" in safe else safe[0]
        phrase = case.expected.missing_information_any[0]
        text = _fake_answer(
            action,
            base.subject_key,
            FAKE_NOT_STATED,
            [f"{phrase} is not recorded (FAKE recording)"],
        )
        plan.append((spec, text))
    return plan


def build_fake_recording(adversarial_dir: Path) -> Recording:
    """Run every fake case through the real orchestrator, recording each model and judge answer."""
    entries: dict[str, dict[str, Any]] = {}
    cases: list[RecordedCase] = []
    judge_response = _fake_response(
        FAKE_JUDGE_MODEL, _fake_judge_text(), Usage(input_tokens=900, output_tokens=60)
    )
    for spec, text in _fake_plan(adversarial_dir):
        model = RecordingClient(
            FakeClient(
                model=FAKE_MODEL,
                script=[
                    _fake_response(FAKE_MODEL, text, Usage(input_tokens=1200, output_tokens=180))
                ],
            )
        )
        judge = RecordingClient(ConstantClient(FAKE_JUDGE_MODEL, judge_response))
        harness = Harness(
            model=model,
            judge=judge,
            judge_model=FAKE_JUDGE_MODEL,
            tools=_recorded_tools,
            checker=_recorded_checker,
            budget=None,
            store=MemoryRunStore(),
        )
        _evaluate_one(spec, harness)
        entries.update(model.entries)
        entries.update(judge.entries)
        cases.append(
            RecordedCase(
                kind=spec.kind,
                case_id=spec.case_id,
                rule_id=spec.request.rule_id,
                rule_reason=spec.request.rule_reason,
                subject_type=spec.request.subject_type,
                subject_key=spec.request.subject_key,
                exception_id=spec.request.exception_id,
                case_ref=spec.request.case_ref,
                as_of=spec.request.as_of,
                facts_of_record=spec.facts,
                tool_answers=dict(spec.tool_answers),
                checker_rounds=[[dict(v) for v in r] for r in spec.checker_rounds],
            )
        )
    return Recording(
        source=FAKE_SOURCE,
        model=FAKE_MODEL,
        judge_model=FAKE_JUDGE_MODEL,
        entries=entries,
        cases=tuple(cases),
    )


# ---- command line -------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ct_assistant.evals.runner")
    parser.add_argument("--mode", choices=("live", "replay"), default=None)
    parser.add_argument(
        "--write-fake-recording",
        action="store_true",
        help="rebuild the FAKE recording file (maintainers only; the output is labelled fake)",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    paths: Paths | None = None,
) -> int:
    args = _parser().parse_args(argv)
    env: Mapping[str, str] = os.environ if environ is None else environ
    where = paths if paths is not None else default_paths()
    try:
        if args.write_fake_recording:
            save_recording(where.recording, build_fake_recording(where.adversarial))
            print(f"wrote the FAKE recording to {where.recording}")
            return EXIT_OK
        if args.mode is None:
            raise UsageError("choose --mode live or --mode replay")
        return run_eval(args.mode, environ=env, paths=where)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
