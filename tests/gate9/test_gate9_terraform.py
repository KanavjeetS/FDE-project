"""Gate 9 Track A, G9.2 and G9.3: Terraform static checks and the credential-free offline plan.

Offline only, no AWS call: fmt, init -backend=false, validate and checkov read the repo; the offline
plan runs with dummy keys through `make tf-plan-offline`; the plan-shape suite in tests/terraform
reads `terraform show -json` of its own offline plans (PHASE_9_PLAN section 1, D4).
Run with: uv run pytest -q --no-cov tests/gate9/test_gate9_terraform.py
"""

# ruff: noqa: S603
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TF_ENV = REPO_ROOT / "infra" / "terraform" / "envs" / "staging"
LONG_S = 1800


def _run(argv: list[str], timeout: int = LONG_S) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=REPO_ROOT, capture_output=True, text=True, timeout=timeout, check=False
    )


def _tail(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit {result.returncode}\n" + (result.stdout + result.stderr)[-1500:]


def _require(binary: str) -> str:
    found = shutil.which(binary)
    if found is None:
        pytest.skip(f"{binary} is not on PATH")
    return found


def test_g92_terraform_fmt_check() -> None:
    """G9.2: `terraform fmt -check -recursive infra/terraform` exits 0."""
    tf = _require("terraform")
    result = _run([tf, "fmt", "-check", "-recursive", "infra/terraform"])
    assert result.returncode == 0, _tail(result)


def test_g92_terraform_init_backend_false_and_validate() -> None:
    """G9.2: `init -backend=false` and `validate` on envs/staging exit 0 (no backend, no AWS)."""
    tf = _require("terraform")
    init = _run([tf, f"-chdir={TF_ENV}", "init", "-backend=false", "-input=false", "-no-color"])
    assert init.returncode == 0, _tail(init)
    validate = _run([tf, f"-chdir={TF_ENV}", "validate", "-no-color"])
    assert validate.returncode == 0, _tail(validate)


def test_g92_checkov_passes() -> None:
    """G9.2: checkov over infra/terraform reports no failed check (skips carry inline reasons)."""
    uvx = _require("uvx")
    result = _run([uvx, "checkov", "-d", "infra/terraform", "--quiet", "--compact"])
    assert result.returncode == 0, _tail(result)


def test_g93_offline_plan_runs_without_aws() -> None:
    """G9.3: `make tf-plan-offline` (dummy keys, offline = true) exits 0 and writes a plan."""
    _require("make")
    _require("terraform")
    result = _run(["make", "tf-plan-offline"])
    assert result.returncode == 0, _tail(result)
    assert (TF_ENV / "offline.tfplan").is_file(), "offline plan file was not written"


def test_g93_plan_shape_suite_passes() -> None:
    """G9.3: the plan-shape tests (D4 list) on `terraform show -json` pass: tests/terraform."""
    uv = _require("uv")
    result = _run([uv, "run", "pytest", "-q", "--no-cov", "tests/terraform"])
    assert result.returncode == 0, _tail(result)
