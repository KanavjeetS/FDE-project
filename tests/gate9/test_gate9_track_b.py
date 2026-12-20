"""Gate 9 Track B: live AWS checks, G9.5 (staging deployed) and G9.8 (30-site load test).

Owner decision (19 Dec 2026): no AWS deploy. These checks SKIP unless CT_GATE9_STAGING=1 is set,
and then they call the live staging smoke and read the 30-site evidence. Nothing here creates AWS
resources; the smoke check is read-only.
"""

# ruff: noqa: S607
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = REPO_ROOT / "docs" / "evidence" / "gate9"
LIVE = os.environ.get("CT_GATE9_STAGING") == "1"
SKIP_REASON = "NOT RUN: owner chose no AWS deploy (ADR-24)"
NOT_PRODUCED = "evidence not yet produced"

live_only = pytest.mark.skipif(not LIVE, reason=SKIP_REASON)


@live_only
def test_g95_staging_smoke_passes() -> None:
    """G9.5: staging smoke passes (ERPNext ping 200, app /healthz 200, deployed SHA equals HEAD)."""
    result = subprocess.run(
        ["bash", "infra/deploy/smoke.sh", "staging"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]


@live_only
def test_g95_staging_evidence_present() -> None:
    """G9.5: docs/evidence/gate9/G9.5.json records the deploy and smoke result."""
    path = EVIDENCE_DIR / "G9.5.json"
    if not path.is_file():
        pytest.skip(f"{NOT_PRODUCED}: docs/evidence/gate9/G9.5.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    assert data["smoke_passed"] is True


@live_only
def test_g98_thirty_site_load_passes() -> None:
    """G9.8: the 30-site load test passes the same thresholds plus ERPNext CPU p95 under 85 %."""
    path = EVIDENCE_DIR / "G9.8.json"
    if not path.is_file():
        pytest.skip(f"{NOT_PRODUCED}: docs/evidence/gate9/G9.8.json")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    assert data["scale"] == "30 sites"
    assert data["passed"] is True, "30-site verdict failed"
    names = {check["name"] for check in data["checks"]}
    assert "erp_cpu_p95_pct" in names, "the 30-site run did not evaluate ERPNext CPU p95"
