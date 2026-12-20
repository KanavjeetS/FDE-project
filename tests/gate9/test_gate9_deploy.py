"""Gate 9 Track A: deploy scripts in dry-run (ADR-24 D5, PHASE_9_PLAN section 1 G9.5 static part).

Every script runs with --dry-run and a fake environment. A stub `aws` on PATH records any call and
fails, so the test proves that dry-run never reaches AWS. The live deploy is G9.5, which is Track B
(test_gate9_track_b.py).
"""

# ruff: noqa: S603, S607
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY = REPO_ROOT / "infra" / "deploy"
FAKE_ENV = {
    "CT_ARTIFACTS_BUCKET": "ct-gate9-dryrun-bucket",
    "CT_INSTANCE_IDS": "i-0aaa111 i-0bbb222",
    "CT_REGION": "ap-south-1",
}


def _head() -> str:
    if shutil.which("git") is None:
        pytest.skip("git is not on PATH")
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def aws_stub(tmp_path: Path) -> tuple[Path, Path]:
    """A fake `aws` that records its argv and fails. Returns (bin dir, call log)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    call_log = tmp_path / "aws_calls.log"
    stub = bin_dir / "aws"
    stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{call_log}"\nexit 97\n', encoding="utf-8")
    stub.chmod(0o755)
    return bin_dir, call_log


def _env(bin_dir: Path, ci_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "CT_"))}
    env.update(FAKE_ENV)
    env["CT_CI_LOCAL_DIR"] = str(ci_dir)
    env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    return env


def _run(argv: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=300, check=False
    )


def test_deploy_refuses_without_green_ci_record(
    tmp_path: Path, aws_stub: tuple[Path, Path]
) -> None:
    """deploy.sh refuses (non-zero) with no build/ci-local record for HEAD, never calls AWS."""
    bin_dir, call_log = aws_stub
    ci_dir = tmp_path / "ci-empty"
    ci_dir.mkdir()
    result = _run(
        ["bash", str(DEPLOY / "deploy.sh"), "staging", "--dry-run"], _env(bin_dir, ci_dir)
    )
    assert result.returncode != 0
    assert "no CI record" in (result.stdout + result.stderr)
    assert not call_log.exists(), "dry-run reached AWS"


def test_deploy_dry_run_with_green_record(tmp_path: Path, aws_stub: tuple[Path, Path]) -> None:
    """With a green record for HEAD, deploy.sh --dry-run prints the plan and calls no AWS."""
    bin_dir, call_log = aws_stub
    ci_dir = tmp_path / "ci-green"
    ci_dir.mkdir()
    (ci_dir / f"{_head()}.json").write_text('{"green": true}\n', encoding="utf-8")
    result = _run(
        ["bash", str(DEPLOY / "deploy.sh"), "staging", "--dry-run"], _env(bin_dir, ci_dir)
    )
    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    assert "DRY-RUN" in result.stdout
    assert "trainer/" in result.stdout, "dry run does not show the trainer/ exclusion"
    assert not call_log.exists(), "dry-run reached AWS"


@pytest.mark.parametrize(
    "argv",
    [
        ["stop", "staging", "--dry-run"],
        ["start", "staging", "--dry-run"],
    ],
)
def test_stop_start_dry_run(argv: list[str], tmp_path: Path, aws_stub: tuple[Path, Path]) -> None:
    """stop_start.sh --dry-run exits 0 and calls no AWS (D11 cost guard)."""
    bin_dir, call_log = aws_stub
    result = _run(["bash", str(DEPLOY / "stop_start.sh"), *argv], _env(bin_dir, tmp_path))
    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    assert not call_log.exists(), "dry-run reached AWS"


def test_smoke_dry_run(tmp_path: Path, aws_stub: tuple[Path, Path]) -> None:
    """smoke.sh --dry-run exits 0 and calls no AWS (G9.5 smoke, no live host touched)."""
    bin_dir, call_log = aws_stub
    result = _run(
        ["bash", str(DEPLOY / "smoke.sh"), "staging", "--dry-run"], _env(bin_dir, tmp_path)
    )
    assert result.returncode == 0, result.stdout[-1500:] + result.stderr[-1500:]
    assert not call_log.exists(), "dry-run reached AWS"


def test_deploy_scripts_have_valid_bash_syntax() -> None:
    """Every deploy script parses under `bash -n` (static, no execution)."""
    scripts = sorted(DEPLOY.glob("*.sh"))
    assert scripts, "no deploy scripts found"
    for script in scripts:
        result = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True, timeout=60, check=False
        )
        assert result.returncode == 0, f"{script.name}: {result.stderr}"
