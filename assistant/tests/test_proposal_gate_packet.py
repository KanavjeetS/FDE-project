"""Keep all frozen development cases, receipts, and labels reproducible in normal PR CI."""

import json
from pathlib import Path
from runpy import run_path

EVAL = Path(__file__).resolve().parents[1] / "evals" / "proposal-gate"


def test_frozen_packet_matches_checked_in_receipts() -> None:
    report = run_path(str(EVAL / "measure.py"))["evaluate"]()
    assert report == json.loads((EVAL / "candidate.json").read_text())
    assert report["counts"] == {
        "true_proposals": 7,
        "false_proposals": 0,
        "true_blocks": 13,
        "false_blocks": 0,
    }
    assert all(row["stored"] for row in report["rows"])


def test_typed_v2_frozen_packet_and_rendering() -> None:
    typed = EVAL.parent / "typed-evidence-v2"
    report = run_path(str(typed / "measure.py"))["evaluate"]()
    assert report == json.loads((typed / "result.json").read_text())
    assert report["valid_accepted"] == 5
    assert report["invalid_blocked"] == 12
    assert all(r["render_matches"] and r["prompt_bound"] for r in report["rows"])
    assert not any(r["stored_unsafe_draft"] for r in report["rows"])
