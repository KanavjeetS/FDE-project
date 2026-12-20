"""Gate 9 Track A, G9.7: reduced-scale load test (5 sites, local) and the load thresholds module.

The 5-site run is a live local run and is NOT run by this suite. The checks here are:
- the thresholds module (tests/load/thresholds.py) carries the limits the gate names;
- its own unit suite (tests/load/test_thresholds.py) passes;
- once the owner's run has produced docs/evidence/gate9/G9.7.json, that verdict passes at 5 sites;
  before that, the evidence check skips with "evidence not yet produced".
"""

# ruff: noqa: S603
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
THRESHOLDS_PY = REPO_ROOT / "tests" / "load" / "thresholds.py"
EVIDENCE = REPO_ROOT / "docs" / "evidence" / "gate9" / "G9.7.json"
NOT_PRODUCED = "evidence not yet produced"
# Checks every local run must include (names from thresholds.evaluate).
REQUIRED_CHECKS = {"error_rate", "free_ram_min_mb", "no_oom_kills"}


def _thresholds() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gate9_thresholds_under_test", THRESHOLDS_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_g97_thresholds_match_the_gate() -> None:
    """G9.7 / PLAN section 1: p95 read < 2 s, p95 write < 5 s, error rate < 1 %, free RAM > 1 GB.

    Also ERPNext CPU p95 < 85 % (G9.8) and reset under 10 min.
    """
    th = _thresholds()
    assert th.P95_READ_LIMIT_MS == 2000.0
    assert th.P95_WRITE_LIMIT_MS == 5000.0
    assert th.ERROR_RATE_LIMIT == 0.01
    assert th.MIN_FREE_RAM_MB == 1024.0
    assert th.CPU_P95_LIMIT_PCT == 85.0
    assert th.RESET_LIMIT_S == 600.0


def test_g97_thresholds_unit_suite_passes() -> None:
    """The load thresholds module's own tests pass (tests/load/test_thresholds.py)."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    result = subprocess.run(
        [uv, "run", "pytest", "-q", "--no-cov", "tests/load/test_thresholds.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-1500:]


def test_g97_reduced_scale_verdict_passes() -> None:
    """G9.7: 5-site verdict passes; error rate, RAM floor and OOM checks present and green."""
    if not EVIDENCE.is_file():
        pytest.skip(f"{NOT_PRODUCED}: docs/evidence/gate9/G9.7.json")
    data: dict[str, Any] = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    assert data["scale"] == "5 sites"
    assert data["passed"] is True, "5-site verdict failed"
    checks = {check["name"]: check for check in data["checks"]}
    missing = REQUIRED_CHECKS - set(checks)
    assert not missing, f"missing checks: {missing}"
    failing = [name for name, check in checks.items() if not check["passed"]]
    assert not failing, f"failed checks: {failing}"
