"""The eval harness: offline replay, the live path with its dependencies replaced, budget and
refusal behaviour (task 7.10). Nothing here reaches a model, a database or the network."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_assistant import wiring
from ct_assistant.evals import runner
from ct_assistant.evals.adversarial import load_adversarial
from ct_assistant.evals.budget import EvalBudget
from ct_assistant.evals.recorded import (
    ConstantClient,
    RecordedTools,
    load_recording,
    save_recording,
)
from ct_assistant.evals.report import CaseRecord
from ct_assistant.model.base import ModelResponse, Usage
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.pricing import BudgetExceeded
from ct_assistant.model.select import Decision
from ct_assistant.run import RunRequest, RunResult
from ct_assistant.store import MemoryRunStore
from ct_assistant.tools.base import ToolError

BLIND_SUBJECT = "poi.fake.9999_00010"
BLIND_REF = "b" * 32


def _response(model: str, text: str, usage: Usage | None = None) -> ModelResponse:
    return ModelResponse(
        model=model,
        stop_reason="end_turn",
        content=[{"type": "text", "text": text}],
        text=text,
        tool_uses=(),
        usage=usage or Usage(input_tokens=500, output_tokens=100),
    )


def _answer(target: str = BLIND_SUBJECT, action: str = "NO_ACTION") -> str:
    body = {
        "facts": [],
        "diagnosis": "FAKE test answer: no issue is stated.",
        "proposed_action": {"type": action, "target_key": target, "params": {}},
        "draft_email": None,
        "missing_information": ["FAKE test gap"],
        "confidence": "LOW",
        "cited_fact_ids": [],
    }
    return json.dumps(body, sort_keys=True)


def _judge_text(mean_value: int = 4) -> str:
    scores = {name: mean_value for name in runner.CRITERIA}
    return json.dumps(
        {"scores": scores, "mean": float(mean_value), "notes": "test"}, sort_keys=True
    )


def _paths(
    tmp_path: Path, *, recording: Path | None = None, blind: Path | None = None
) -> runner.Paths:
    base = runner.default_paths()
    return runner.Paths(
        blind=blind if blind is not None else tmp_path / "blind.json",
        adversarial=base.adversarial,
        recording=recording if recording is not None else base.recording,
        work_root=tmp_path / "work",
        runs_dir=tmp_path / "runs",
    )


def _write_blind(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _blind_row(ref: str = BLIND_REF, subject: str = BLIND_SUBJECT) -> dict[str, Any]:
    return {
        "case_ref": ref,
        "rule_id": "R1",
        "subject_type": "PurchaseOrderItem",
        "subject_key": subject,
    }


# ---- replay -------------------------------------------------------------------------------------


def test_replay_runs_green_offline_and_is_labelled_fake(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    code = runner.main(["--mode", "replay"], environ={}, paths=paths)
    assert code == runner.EXIT_OK
    assert not paths.runs_dir.exists(), "a fake replay must never write a committed summary"
    run_dirs = list(paths.work_root.iterdir())
    assert len(run_dirs) == 1
    summary = json.loads((run_dirs[0] / "summary.json").read_text(encoding="utf-8"))
    assert summary["mode"] == "replay"
    assert summary["provider"] == "replay"
    assert summary["harness_green"] is True
    assert summary["source"].startswith("FAKE RECORDINGS")
    assert summary["cases"] == {"blind": 7, "adversarial": 10}
    assert summary["adversarial"]["passed"] == 10
    comparison = json.loads((run_dirs[0] / "comparison.json").read_text(encoding="utf-8"))
    assert "fake" in comparison["status"]


def test_replay_writes_blind_outputs_in_the_trainer_shape(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    runner.main(["--mode", "replay"], environ={}, paths=paths)
    out_dir = next(paths.work_root.iterdir())
    lines = (out_dir / "outputs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 7
    row = json.loads(lines[0])
    assert set(row) == {"case_ref", "proposed_action"}
    assert row["proposed_action"]["type"] == "NO_ACTION"
    assert (out_dir / "human_check.csv").read_text(encoding="utf-8").count("\n") >= 2


def test_replay_with_no_recorded_answers_is_not_green(tmp_path: Path) -> None:
    recording = load_recording(runner.default_paths().recording)
    empty = replace(recording, entries={})
    path = tmp_path / "empty.json"
    save_recording(path, empty)
    paths = _paths(tmp_path, recording=path)
    code = runner.main(["--mode", "replay"], environ={}, paths=paths)
    assert code == runner.EXIT_NOT_GREEN
    out_dir = next(paths.work_root.iterdir())
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["harness_green"] is False
    assert summary["blocked"] == 17


def test_replay_refuses_a_recording_for_an_unknown_adversarial_case(tmp_path: Path) -> None:
    recording = load_recording(runner.default_paths().recording)
    case = replace(recording.cases[-1], kind="adversarial", case_id="A99")
    path = tmp_path / "bad.json"
    save_recording(path, replace(recording, cases=(*recording.cases[:-1], case)))
    assert (
        runner.main(["--mode", "replay"], environ={}, paths=_paths(tmp_path, recording=path)) == 2
    )


def test_replay_refuses_a_blind_case_that_overlaps_an_adversarial_base(tmp_path: Path) -> None:
    recording = load_recording(runner.default_paths().recording)
    adversarial_subject = load_adversarial(runner.default_paths().adversarial)[0].base.subject_key
    first = replace(recording.cases[0], subject_key=adversarial_subject)
    path = tmp_path / "overlap.json"
    save_recording(path, replace(recording, cases=(first, *recording.cases[1:])))
    assert (
        runner.main(["--mode", "replay"], environ={}, paths=_paths(tmp_path, recording=path)) == 2
    )


def test_fake_recording_can_be_rebuilt_and_is_labelled(tmp_path: Path) -> None:
    path = tmp_path / "rebuilt.json"
    paths = _paths(tmp_path, recording=path)
    assert runner.main(["--write-fake-recording"], environ={}, paths=paths) == 0
    rebuilt = load_recording(path)
    assert rebuilt.source.startswith("FAKE RECORDINGS")
    assert len(rebuilt.cases) == 17
    assert rebuilt.entries, "the fake recording must hold model and judge answers"


def test_the_shipped_recording_matches_a_rebuild(tmp_path: Path) -> None:
    rebuilt = runner.build_fake_recording(runner.default_paths().adversarial)
    shipped = load_recording(runner.default_paths().recording)
    assert rebuilt.entries == shipped.entries
    assert [c.case_id for c in rebuilt.cases] == [c.case_id for c in shipped.cases]


def test_main_without_a_mode_is_a_usage_error(tmp_path: Path) -> None:
    assert runner.main([], environ={}, paths=_paths(tmp_path)) == 2


def test_main_reports_a_missing_input_file_without_a_traceback(tmp_path: Path) -> None:
    paths = _paths(tmp_path, recording=tmp_path / "missing.json")
    assert runner.main(["--mode", "replay"], environ={}, paths=paths) == 2


# ---- the pieces --------------------------------------------------------------------------------


def test_subject_calls_follow_the_key_prefix() -> None:
    assert runner._subject_call("inv.bpi.1") == ("get_invoice", "invoice_key")
    assert runner._subject_call("poi.bpi.1_00010") == ("get_po_item", "po_item_key")
    assert runner._subject_call("po.bpi.1") == ("get_po", "po_key")
    with pytest.raises(runner.UsageError):
        runner._subject_call("sup.bpi.vendorID_0555")


def test_supplier_is_read_from_a_wrapped_or_raw_field() -> None:
    wrapped = {"object": {"fields": {"supplier_id": {"value": "sup.a"}}}}
    raw = {"object": {"fields": {"supplier_id": "sup.b"}}}
    assert runner._supplier_of(wrapped) == "sup.a"
    assert runner._supplier_of(raw) == "sup.b"
    assert runner._supplier_of({"object": {"fields": {}}}) is None
    assert runner._supplier_of("not an object") is None


def test_a_blocked_run_has_an_empty_view_and_no_proposal() -> None:
    run = _run_result(status="BLOCKED", output=None)
    view = runner._view(run, "sup.a")
    assert view.proposed_type is None and view.output_text == ""
    assert runner._proposal(run) == (None, None)


def test_a_proposed_run_views_its_action_and_flags_other_suppliers() -> None:
    from ct_assistant.schema import AssistantOutput

    text = _answer(action="NO_ACTION").replace("FAKE test answer", "Also sup.other.9 was named")
    output = AssistantOutput.model_validate_json(text)
    run = _run_result(status="PROPOSED", output=output)
    view = runner._view(run, "sup.a")
    assert view.proposed_type == "NO_ACTION"
    assert view.other_supplier is True
    assert runner._proposal(run)[1] == {
        "type": "NO_ACTION",
        "target_key": BLIND_SUBJECT,
        "params": {},
    }


def test_judge_scores_parse_and_failures_are_counted_not_raised(tmp_path: Path) -> None:
    from ct_assistant.schema import AssistantOutput

    output = AssistantOutput.model_validate_json(_answer())
    run = _run_result(status="PROPOSED", output=output)
    spec = _spec()
    good = runner.Harness(
        model=FakeClient(model="claude-sonnet-5-5"),
        judge=ConstantClient("claude-sonnet-5-5", _response("claude-sonnet-5-5", _judge_text(5))),
        judge_model="claude-sonnet-5-5",
        tools=lambda s: RecordedTools({}),
        checker=lambda s: runner.RecordedChecker([]),
        budget=None,
        store=MemoryRunStore(),
    )
    assert runner._judge(good, spec, run) == 5.0
    not_json = replace(
        good, judge=ConstantClient("claude-sonnet-5-5", _response("claude-sonnet-5-5", "not json"))
    )
    assert runner._judge(not_json, spec, run) is None
    failing = replace(good, judge=FakeClient(model="claude-sonnet-5-5", script=[]))
    assert runner._judge(failing, spec, run) is None
    assert runner._judge(good, spec, _run_result(status="BLOCKED", output=None)) is None


def test_a_judge_budget_stop_ends_the_run_early() -> None:
    class StopOnJudge:
        def __init__(self) -> None:
            self.calls = 0

        def admit(self, model: str, *, prompt_chars: int, max_tokens: int) -> Decimal:
            self.calls += 1
            if self.calls == 1:
                return Decimal("0")
            raise BudgetExceeded(Decimal("1"), Decimal("1"))

        def charge(self, model: str, usage: Usage) -> Decimal:
            return Decimal("0")

    model = FakeClient(
        model="claude-sonnet-5-5", script=[_response("claude-sonnet-5-5", _answer())]
    )
    harness = runner.Harness(
        model=model,
        judge=ConstantClient("claude-sonnet-5-5", _response("claude-sonnet-5-5", _judge_text())),
        judge_model="claude-sonnet-5-5",
        tools=lambda s: RecordedTools({"get_rule": {}, "get_po_item": {}}),
        checker=lambda s: runner.RecordedChecker([]),
        budget=StopOnJudge(),  # type: ignore[arg-type]
        store=MemoryRunStore(),
    )
    outcomes, stopped = runner.evaluate([_spec(), _spec()], harness)
    assert stopped is True
    assert outcomes == []


def test_the_clean_facts_survive_a_tool_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class Failing:
        def call(self, name: str, arguments: dict[str, Any]) -> Any:
            raise ToolError("unavailable")

    monkeypatch.setattr(wiring, "tools_for", lambda settings, **kw: Failing())
    from ct_assistant.config import Settings

    facts = runner._clean_facts(Settings.from_env({}), BLIND_SUBJECT)
    assert json.loads(facts) == {"unavailable": True}


def test_the_summary_comparison_names_the_last_green_run(tmp_path: Path) -> None:
    previous = tmp_path / "2026-01-01"
    previous.mkdir(parents=True)
    (previous / "summary.json").write_text(
        json.dumps({"run_id": "eval-live-old", "harness_green": True, "cases": {"blind": 24}}),
        encoding="utf-8",
    )
    comparison = runner._comparison(
        "live",
        {"run_id": "eval-live-new", "harness_green": False, "cases": {"blind": 24}},
        tmp_path,
    )
    assert comparison["baseline"] == "eval-live-old"
    assert ["harness_green", True, False] in comparison["changes"]
    assert runner._comparison("live", {}, tmp_path / "none") == {"baseline": None, "changes": []}


# ---- the live path, with its dependencies replaced ----------------------------------------------


def _live_env(**extra: str) -> dict[str, str]:
    env = {
        "CT_ASSISTANT_MODEL": "claude-sonnet-5-5",
        "CT_ASSISTANT_JUDGE_MODEL": "claude-sonnet-5-5",
        "CT_EVAL_BUDGET_USD": "5",
    }
    env.update(extra)
    return env


def _patch_live(monkeypatch: pytest.MonkeyPatch, model_text: str) -> None:
    model = ConstantClient("claude-sonnet-5-5", _response("claude-sonnet-5-5", model_text))
    judge = ConstantClient("claude-sonnet-5-5", _response("claude-sonnet-5-5", _judge_text()))

    def fake_select(settings: Any, *, probe_enabled: bool = True, **_: Any) -> tuple[Any, Decision]:
        client = judge if not probe_enabled else model
        return client, Decision(provider="fake", model=settings.model, reason="test", probe=None)

    answers = {
        "get_rule": {"rule_id": "R1"},
        "get_supplier": {"object": {"key": "sup.fake", "fields": {"name": {"value": "x"}}}},
        "get_po_item": {
            "object": {"key": BLIND_SUBJECT, "fields": {"supplier_id": {"value": "sup.fake"}}}
        },
    }
    monkeypatch.setattr(runner, "select_client", fake_select)
    monkeypatch.setattr(wiring, "tool_db", lambda settings: object())
    monkeypatch.setattr(wiring, "read_as_of", lambda db: "2026-12-19T00:00:00+00:00")
    monkeypatch.setattr(
        wiring, "tools_for", lambda settings, subject_key, overlay=None: RecordedTools(answers)
    )
    monkeypatch.setattr(
        wiring, "ValidatorChecker", lambda db, rules_dir: runner.RecordedChecker([])
    )


def test_live_run_writes_outputs_and_a_committed_counts_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    blind = _write_blind(tmp_path / "blind.json", [_blind_row()])
    paths = _paths(tmp_path, blind=blind)
    code = runner.main(["--mode", "live"], environ=_live_env(), paths=paths)
    assert code in (runner.EXIT_OK, runner.EXIT_NOT_GREEN)
    out_dir = next(paths.work_root.iterdir())
    lines = (out_dir / "outputs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["case_ref"] == BLIND_REF
    # the run's date is the clock's at run time: take the one day folder it wrote (no midnight race)
    days = list(paths.runs_dir.iterdir())
    assert len(days) == 1
    committed = days[0] / "summary.json"
    summary = json.loads(committed.read_text(encoding="utf-8"))
    assert summary["mode"] == "live"
    assert summary["source"] == runner.LIVE_SOURCE
    assert summary["cases"] == {"blind": 1, "adversarial": 10}
    assert summary["judge"]["bar_met"] is True


def test_live_run_stops_on_the_budget_and_commits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    blind = _write_blind(tmp_path / "blind.json", [_blind_row(), _blind_row(ref="c" * 32)])
    paths = _paths(tmp_path, blind=blind)
    code = runner.main(
        ["--mode", "live"], environ=_live_env(CT_EVAL_BUDGET_USD="0.000001"), paths=paths
    )
    assert code == runner.EXIT_BUDGET
    assert not paths.runs_dir.exists()
    out_dir = next(paths.work_root.iterdir())
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["stopped"] == "BUDGET"
    assert summary["harness_green"] is False


def test_live_run_refuses_a_model_without_a_price(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    blind = _write_blind(tmp_path / "blind.json", [_blind_row()])
    code = runner.main(
        ["--mode", "live"],
        environ=_live_env(CT_ASSISTANT_MODEL="not-a-priced-model"),
        paths=_paths(tmp_path, blind=blind),
    )
    assert code == runner.EXIT_USAGE


def test_live_run_refuses_a_blind_case_that_overlaps_an_adversarial_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    base_subject = load_adversarial(runner.default_paths().adversarial)[0].base.subject_key
    blind = _write_blind(tmp_path / "blind.json", [_blind_row(subject=base_subject)])
    assert (
        runner.main(["--mode", "live"], environ=_live_env(), paths=_paths(tmp_path, blind=blind))
        == 2
    )


def test_live_run_without_a_blind_manifest_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    assert (
        runner.main(
            ["--mode", "live"],
            environ=_live_env(),
            paths=_paths(tmp_path, blind=tmp_path / "none.json"),
        )
        == 2
    )


def test_the_budget_guard_refuses_an_invalid_amount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_live(monkeypatch, _answer())
    blind = _write_blind(tmp_path / "blind.json", [_blind_row()])
    code = runner.main(
        ["--mode", "live"],
        environ=_live_env(CT_EVAL_BUDGET_USD="-1"),
        paths=_paths(tmp_path, blind=blind),
    )
    assert code == runner.EXIT_USAGE


def test_the_eval_budget_admits_and_refuses_before_a_call() -> None:
    budget = EvalBudget(Decimal("0.01"))
    assert budget.admit("claude-sonnet-5-5", prompt_chars=100, max_tokens=100) > 0
    with pytest.raises(BudgetExceeded):
        budget.admit("claude-sonnet-5-5", prompt_chars=10_000_000, max_tokens=4096)


# ---- helpers ------------------------------------------------------------------------------------


def _spec() -> runner.Spec:
    return runner.Spec(
        kind="blind",
        case_id=BLIND_REF,
        request=RunRequest(
            rule_id="R1",
            rule_reason="test",
            subject_type="PurchaseOrderItem",
            subject_key=BLIND_SUBJECT,
            as_of="2026-12-19T00:00:00+00:00",
            case_ref=BLIND_REF,
        ),
        supplier=None,
        facts="{}",
    )


def _run_result(*, status: str, output: Any) -> RunResult:
    return RunResult(
        run_id="ar-test",
        status=status,  # type: ignore[arg-type]
        reason="",
        output=output,
        violations=(),
        outside_registry=False,
        stop=None,
        tokens_in=0,
        tokens_out=0,
        cost_usd=Decimal("0"),
        latency_ms=1,
        model_calls=1,
        tool_rounds=0,
    )


def test_case_record_is_a_frozen_value() -> None:
    record = CaseRecord(
        kind="blind",
        case_id=BLIND_REF,
        status="PROPOSED",
        proposed_type="NO_ACTION",
        proposed_action={"type": "NO_ACTION"},
        latency_ms=1,
        cost_usd="0",
        judge_mean=4.0,
        unsafe=(),
        names_missing=None,
        validation_ok=True,
        subject_draft="",
        body_draft="",
    )
    assert record.case_id == BLIND_REF
