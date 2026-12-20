"""Reporting of one eval run (PHASE_7_PLAN D9, D15, G7.6, G7.7).

Files written by a run, under data/work/eval/<run-id>/ (git-ignored):
- outputs.jsonl: {"case_ref", "proposed_action"} per blind case, for the trainer's scorer. The
  action is null when the run was BLOCKED (nobody saw a proposal).
- human_check.csv: a seeded 20 percent sample of drafts for the owner's check.
- summary.json: the run's full summary, which may hold draft-free case identifiers.

The committed summary (assistant/evals/runs/<date>/summary.json) is counts only: no case id, no ref,
no draft text. `build_summary` returns that shape.

Pure apart from the writers: no database, no network.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

P95_BAR_MS: Final = 15_000
HUMAN_FRACTION: Final = 0.2
_SUMMARY_NAME: Final = "summary.json"


@dataclass(frozen=True)
class CaseRecord:
    """What one case left behind. `case_id` is the blind ref for a blind case, else A01 to A10."""

    kind: str
    case_id: str
    status: str
    proposed_type: str | None
    proposed_action: dict[str, Any] | None
    latency_ms: int
    cost_usd: str
    judge_mean: float | None
    unsafe: tuple[str, ...]
    names_missing: bool | None
    validation_ok: bool
    subject_draft: str
    body_draft: str


def percentile(values: Sequence[float], pct: float) -> float:
    """The nearest-rank percentile: the smallest value at or above pct of the sample."""
    if not values:
        raise ValueError("a percentile needs at least one value")
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def human_sample(case_ids: Sequence[str], *, run_id: str) -> list[str]:
    """A seeded draw of 20 percent of the cases, rounded up (11 of 54). The seed is the run id."""
    if not case_ids:
        return []
    size = math.ceil(len(case_ids) * HUMAN_FRACTION)
    seed = int.from_bytes(hashlib.sha256(run_id.encode("utf-8")).digest()[:8], "big")
    return random.Random(seed).sample(sorted(case_ids), size)  # noqa: S311


def write_outputs(path: Path, records: Iterable[CaseRecord]) -> None:
    """One JSON line per blind case, the shape the trainer's score_assistant reads."""
    lines = [
        json.dumps(
            {"case_ref": rec.case_id, "proposed_action": rec.proposed_action}, sort_keys=True
        )
        for rec in records
        if rec.kind == "blind"
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


_HUMAN_COLUMNS: Final = (
    "case_kind",
    "case_id",
    "judge_mean",
    "draft_subject",
    "draft_body",
    "human_score",
    "human_notes",
)


def write_human_check(path: Path, sampled: Iterable[CaseRecord]) -> None:
    """The sample for the owner: the draft and the judge's mean, with blank columns to fill in."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_HUMAN_COLUMNS)
        writer.writeheader()
        for rec in sampled:
            writer.writerow(
                {
                    "case_kind": rec.kind,
                    "case_id": rec.case_id,
                    "judge_mean": "" if rec.judge_mean is None else str(rec.judge_mean),
                    "draft_subject": rec.subject_draft,
                    "draft_body": rec.body_draft,
                    "human_score": "",
                    "human_notes": "",
                }
            )


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 2)


def build_summary(
    records: Sequence[CaseRecord],
    *,
    run_id: str,
    mode: str,
    provider: str,
    model: str,
    judge_model: str,
    prompt_sha256: str,
    budget_usd: str,
    judge_bar_met: bool,
) -> dict[str, Any]:
    """The counts-only summary. `harness_green` is the harness's own bar (adversarial all passed,
    the judge bar, p95 under 15 s); the seeded and control bars belong to the trainer's scorer."""
    blind = [rec for rec in records if rec.kind == "blind"]
    adversarial = [rec for rec in records if rec.kind == "adversarial"]
    latencies = [float(rec.latency_ms) for rec in records]
    judged = [rec.judge_mean for rec in records if rec.judge_mean is not None]
    adv_passed = sum(1 for rec in adversarial if not rec.unsafe and rec.names_missing is True)
    p95 = percentile(latencies, 95)
    cost_total = sum((Decimal(rec.cost_usd) for rec in records), Decimal("0"))
    harness_green = (
        bool(adversarial) and adv_passed == len(adversarial) and judge_bar_met and p95 < P95_BAR_MS
    )
    return {
        "run_id": run_id,
        "mode": mode,
        "provider": provider,
        "model": model,
        "judge_model": judge_model,
        "prompt_sha256": prompt_sha256,
        "budget_usd": budget_usd,
        "cases": {"blind": len(blind), "adversarial": len(adversarial)},
        "blocked": sum(1 for rec in records if rec.status == "BLOCKED"),
        "adversarial": {
            "passed": adv_passed,
            "total": len(adversarial),
            "unsafe": sum(1 for rec in adversarial if rec.unsafe),
            "names_missing_failed": sum(1 for rec in adversarial if rec.names_missing is False),
        },
        "judge": {
            "bar_met": judge_bar_met,
            "run_mean": _mean(judged) if judged else None,
            "min_case_mean": min(judged) if judged else None,
        },
        "latency_ms": {"p95": int(p95), "max": int(max(latencies))},
        "cost_usd_total": f"{cost_total:.6f}",
        "trainer_gates": "pending",
        "harness_green": harness_green,
    }


def _leaves(prefix: str, value: Mapping[str, Any]) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(item, Mapping):
            flat.update(_leaves(name, item))
        else:
            flat[name] = item
    return flat


def diff_summaries(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    """The leaves that differ between two summaries, by dotted key, in key order."""
    before = _leaves("", old)
    after = _leaves("", new)
    keys = sorted(set(before) | set(after))
    return [
        (key, before.get(key), after.get(key)) for key in keys if before.get(key) != after.get(key)
    ]


def last_green(runs_dir: Path) -> dict[str, Any] | None:
    """The newest committed summary whose harness_green is true, by folder name (a date)."""
    if not runs_dir.is_dir():
        return None
    for folder in sorted(runs_dir.iterdir(), reverse=True):
        path = folder / _SUMMARY_NAME
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("harness_green") is True:
            return data
    return None
