"""Gate 9 Track A, G9.1: hidden-set proof run and miss log (PHASE_9_PLAN D6).

The proof is a live local run and is NOT run by this suite. The checks here are:
- the proof script's static safety suite (tests/infra/test_proof_hidden.py) passes;
- once the owner's run has produced evidence, the evidence and the miss log agree; before that,
  each evidence check skips with "evidence not yet produced".
Hidden-set content is never read: trainer/answer_key* is not opened.
"""

# ruff: noqa: S603
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = REPO_ROOT / "docs" / "evidence" / "gate9" / "G9.1.json"
TRAINER = REPO_ROOT / "trainer"
MISS_LOG = TRAINER / "MISS_LOG.md"
NOT_PRODUCED = "evidence not yet produced"


def _evidence() -> dict[str, Any]:
    if not EVIDENCE.is_file():
        pytest.skip(f"{NOT_PRODUCED}: docs/evidence/gate9/G9.1.json")
    data: dict[str, Any] = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    return data


def test_g91_proof_static_safety_suite_passes() -> None:
    """G9.1: proof_hidden.sh refuses controltower, drops ct_marking, prints counts only (static)."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    result = subprocess.run(
        [uv, "run", "pytest", "-q", "--no-cov", "tests/infra/test_proof_hidden.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]


def test_g91_run_record_and_miss_log_exist() -> None:
    """G9.1: run record trainer/runs/proof-hidden-<sha8>.json and trainer/MISS_LOG.md exist."""
    records = sorted((TRAINER / "runs").glob("proof-hidden-*.json"))
    if not records:
        pytest.skip(f"{NOT_PRODUCED}: trainer/runs/proof-hidden-<sha8>.json")
    assert MISS_LOG.is_file(), "trainer/MISS_LOG.md is missing"


def test_g91_counts_agree_and_rules_unchanged() -> None:
    """G9.1: every miss has a logged row with a root-cause class; no rule changed for hidden set."""
    data = _evidence()
    assert data["misses"] == data["miss_log_rows"], "miss count and miss-log rows differ"
    assert data["unclassified_misses"] == 0, "a miss has no root-cause class"
    assert data["rules_changed_for_hidden"] is False, "a rule changed because of a hidden result"
