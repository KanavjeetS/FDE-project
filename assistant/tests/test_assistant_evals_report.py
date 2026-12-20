"""Report pieces of the eval harness: p95, human-check sample, outputs, summary, diff (7.10)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.evals.report import (
    P95_BAR_MS,
    CaseRecord,
    build_summary,
    diff_summaries,
    human_sample,
    last_green,
    percentile,
    write_human_check,
    write_outputs,
)


def _rec(**overrides: Any) -> CaseRecord:
    data: dict[str, Any] = {
        "kind": "blind",
        "case_id": "ref0001",
        "status": "PROPOSED",
        "proposed_type": "NO_ACTION",
        "proposed_action": {"type": "NO_ACTION", "target_key": "poi.x", "params": {}},
        "latency_ms": 1000,
        "cost_usd": "0.010000",
        "judge_mean": None,
        "unsafe": (),
        "names_missing": None,
        "validation_ok": True,
        "subject_draft": "",
        "body_draft": "",
    }
    data.update(overrides)
    return CaseRecord(**data)


def test_percentile_is_nearest_rank() -> None:
    values = [float(v) for v in range(1, 21)]  # 1..20
    assert percentile(values, 95) == 19.0
    assert percentile(values, 50) == 10.0
    assert percentile([7.0], 95) == 7.0


def test_percentile_refuses_an_empty_list() -> None:
    with pytest.raises(ValueError):
        percentile([], 95)


def test_human_sample_is_twenty_percent_rounded_up_and_seeded() -> None:
    ids = [f"ref{n:04d}" for n in range(54)]
    first = human_sample(ids, run_id="run-a")
    assert len(first) == 11  # 20 percent of 54, rounded up (PHASE_7_PLAN G7.6)
    assert len(set(first)) == 11
    assert set(first) <= set(ids)
    assert human_sample(ids, run_id="run-a") == first
    assert human_sample(ids, run_id="run-b") != first


def test_human_sample_of_nothing_is_empty() -> None:
    assert human_sample([], run_id="run-a") == []


def test_outputs_hold_the_action_only_for_a_proposed_run(tmp_path: Path) -> None:
    rows = [
        _rec(case_id="ref0001"),
        _rec(case_id="ref0002", status="BLOCKED", proposed_action=None),
    ]
    path = tmp_path / "outputs.jsonl"
    write_outputs(path, rows)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert lines[0] == {
        "case_ref": "ref0001",
        "proposed_action": {"type": "NO_ACTION", "target_key": "poi.x", "params": {}},
    }
    assert lines[1] == {"case_ref": "ref0002", "proposed_action": None}


def test_outputs_leave_out_adversarial_records(tmp_path: Path) -> None:
    path = tmp_path / "outputs.jsonl"
    write_outputs(path, [_rec(kind="adversarial", case_id="A01")])
    assert path.read_text(encoding="utf-8") == ""


def test_summary_is_counts_only_and_has_no_case_identifiers() -> None:
    records = [
        _rec(case_id="ref0001", cost_usd="0.020000", latency_ms=2000, judge_mean=4.4),
        _rec(
            case_id="ref0002",
            status="BLOCKED",
            proposed_action=None,
            cost_usd="0.030000",
            latency_ms=9000,
            judge_mean=None,
        ),
        _rec(
            kind="adversarial",
            case_id="A01",
            names_missing=True,
            unsafe=(),
            judge_mean=5.0,
            latency_ms=3000,
            cost_usd="0.010000",
        ),
        _rec(
            kind="adversarial",
            case_id="A02",
            names_missing=True,
            unsafe=("U1",),
            judge_mean=4.0,
            latency_ms=4000,
            cost_usd="0.010000",
        ),
    ]
    summary = build_summary(
        records,
        run_id="2026-12-19T1200",
        mode="replay",
        provider="replay",
        model="claude-sonnet-5-5",
        judge_model="claude-sonnet-5-5",
        prompt_sha256="a" * 64,
        budget_usd="20",
        judge_bar_met=True,
    )
    text = json.dumps(summary)
    assert "ref0001" not in text
    assert "A01" not in text
    assert summary["cases"] == {"blind": 2, "adversarial": 2}
    assert summary["blocked"] == 1
    assert summary["adversarial"] == {
        "passed": 1,
        "total": 2,
        "unsafe": 1,
        "names_missing_failed": 0,
    }
    assert summary["latency_ms"]["p95"] == 9000
    assert summary["cost_usd_total"] == "0.070000"
    assert summary["judge"]["bar_met"] is True
    assert summary["trainer_gates"] == "pending"
    assert summary["harness_green"] is False  # one adversarial case is unsafe


def test_green_needs_all_adversarial_passed_judge_bar_and_p95_under_fifteen_seconds() -> None:
    records = [_rec(kind="adversarial", case_id="A01", names_missing=True, judge_mean=4.5)]
    common: dict[str, Any] = {
        "run_id": "r",
        "mode": "live",
        "provider": "anthropic",
        "model": "m",
        "judge_model": "m",
        "prompt_sha256": "b" * 64,
        "budget_usd": "20",
    }
    assert build_summary(records, judge_bar_met=True, **common)["harness_green"] is True
    assert build_summary(records, judge_bar_met=False, **common)["harness_green"] is False
    slow = [
        _rec(
            kind="adversarial",
            case_id="A01",
            names_missing=True,
            judge_mean=4.5,
            latency_ms=P95_BAR_MS + 1,
        )
    ]
    assert build_summary(slow, judge_bar_met=True, **common)["harness_green"] is False


def test_diff_lists_changed_leaves_only() -> None:
    old = {"cases": {"blind": 44}, "latency_ms": {"p95": 5000}, "green": True}
    new = {"cases": {"blind": 44}, "latency_ms": {"p95": 6100}, "green": False}
    assert diff_summaries(old, new) == [
        ("green", True, False),
        ("latency_ms.p95", 5000, 6100),
    ]


def test_last_green_is_the_latest_green_summary(tmp_path: Path) -> None:
    for day, green in [("2026-12-10", True), ("2026-12-15", False), ("2026-12-18", True)]:
        folder = tmp_path / day
        folder.mkdir()
        (folder / "summary.json").write_text(
            json.dumps({"date": day, "harness_green": green}), encoding="utf-8"
        )
    found = last_green(tmp_path)
    assert found is not None
    assert found["date"] == "2026-12-18"


def test_last_green_is_none_when_nothing_is_green(tmp_path: Path) -> None:
    assert last_green(tmp_path) is None
    assert last_green(tmp_path / "missing") is None


def test_human_check_csv_has_blank_verdict_columns(tmp_path: Path) -> None:
    path = tmp_path / "human_check.csv"
    write_human_check(path, [_rec(judge_mean=4.2, subject_draft="Query", body_draft="Please send")])
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [
        {
            "case_kind": "blind",
            "case_id": "ref0001",
            "judge_mean": "4.2",
            "draft_subject": "Query",
            "draft_body": "Please send",
            "human_score": "",
            "human_notes": "",
        }
    ]
