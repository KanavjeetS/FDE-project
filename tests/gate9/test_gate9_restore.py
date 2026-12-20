"""Gate 9 Track A, G9.6: backup and restore rehearsal under 30 minutes (PHASE_9_PLAN D7).

The rehearsal is a live local run and is NOT run by this suite. The checks here are:
- the backup and restore scripts' static and dry-run safety suite
  (tests/infra/test_restore_scripts.py) passes: ctrestore project only, refusal of project `ct`,
  checksum gate, no AWS upload by default;
- once the owner's rehearsal has produced docs/evidence/gate9/G9.6.json, the timing and checks
  agree; before that, the evidence check skips with "evidence not yet produced".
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
EVIDENCE = REPO_ROOT / "docs" / "evidence" / "gate9" / "G9.6.json"
BUDGET_S = 1800
NOT_PRODUCED = "evidence not yet produced"


def test_g96_backup_and_restore_static_suite_passes() -> None:
    """G9.6: backup_all.sh and restore_rehearsal.sh pass their static and dry-run safety tests."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    result = subprocess.run(
        [uv, "run", "pytest", "-q", "--no-cov", "tests/infra/test_restore_scripts.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]


def test_g96_rehearsal_under_budget_and_verified() -> None:
    """G9.6: elapsed_s under 1800, checksums verified, restored counts equal the source."""
    if not EVIDENCE.is_file():
        pytest.skip(f"{NOT_PRODUCED}: docs/evidence/gate9/G9.6.json")
    data: dict[str, Any] = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    assert data["elapsed_s"] < BUDGET_S, f"restore took {data['elapsed_s']} s (budget {BUDGET_S} s)"
    assert data["checksums_verified"] is True, "backup checksums were not verified"
    assert data["counts_match"] is True, "restored row counts differ from the source"
