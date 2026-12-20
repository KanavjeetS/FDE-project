"""Gate 9 Track A, G9.4: the local CI substitute (scripts/ci_local.sh, ADR-24 D1).

Both checks run on a throwaway clone of HEAD under /tmp, removed afterwards. The main working tree
is never used, so its dirty state and its build/ directory are left alone.
"""

# ruff: noqa: S603, S607
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
# The step names scripts/ci_local.sh records, in order (mirror of ci.yml quality job).
CI_LOCAL_STEPS = [
    "worktree",
    "submodules",
    "install",
    "pre-commit",
    "pytest-coverage-85",
    "ct_hooks-tests",
    "web-test",
    "web-build",
]


def _git(*args: str, cwd: Path = REPO_ROOT) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=600, check=False
    )
    assert result.returncode == 0, f"git {args[0]} failed: {result.stderr[-500:]}"
    return result.stdout.strip()


@pytest.fixture
def head_clone() -> Iterator[Path]:
    """A throwaway clone checked out at the repo's HEAD commit, under /tmp, deleted on teardown."""
    if shutil.which("git") is None:
        pytest.skip("git is not on PATH")
    if not Path("/tmp").is_dir():  # noqa: S108
        pytest.skip("throwaway clone base directory is not available")
    head = _git("rev-parse", "HEAD")
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "scripts/ci_local.sh"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if tracked.returncode != 0:
        pytest.skip(
            "scripts/ci_local.sh is not committed, so HEAD has no CI substitute"
            " to run; commit the Phase 9 work first (NOT RUN)"
        )
    parent = Path(tempfile.mkdtemp(prefix="gate9-ci-", dir="/tmp"))
    clone = parent / "clone"
    try:
        _git(
            "clone",
            "--quiet",
            "--no-hardlinks",
            "--no-checkout",
            str(REPO_ROOT),
            str(clone),
            cwd=parent,
        )
        _git("checkout", "--quiet", "--detach", head, cwd=clone)
        assert _git("rev-parse", "HEAD", cwd=clone) == head
        yield clone
    finally:
        shutil.rmtree(parent, ignore_errors=True)


def test_g94_refuses_dirty_tree(head_clone: Path) -> None:
    """G9.4: ci_local.sh refuses a dirty tree (exit 2) and writes no record."""
    (head_clone / "dirty-marker.txt").write_text("uncommitted\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "scripts/ci_local.sh"],
        cwd=head_clone,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 2, f"expected refusal (exit 2), got {result.returncode}"
    assert "dirty" in result.stderr
    assert not (head_clone / "build" / "ci-local").exists(), "a record was written for a dirty tree"


def test_g94_clean_clone_writes_green_record(head_clone: Path) -> None:
    """G9.4: on a clean clone of HEAD, ci_local.sh writes build/ci-local/<sha>.json with every step
    green and the sha256 of the full log. This runs the whole quality job (uv sync, pytest with the
    85 % gate, pnpm install, web test and build), so it is slow.
    """
    sha = _git("rev-parse", "HEAD", cwd=head_clone)
    subprocess.run(
        ["bash", "scripts/ci_local.sh"],
        cwd=head_clone,
        capture_output=True,
        text=True,
        timeout=5400,
        check=False,
    )
    record_path = head_clone / "build" / "ci-local" / f"{sha}.json"
    assert record_path.is_file(), f"no CI record written at {record_path.name}"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["sha"] == sha
    assert [step["name"] for step in record["steps"]] == CI_LOCAL_STEPS
    log_bytes = (head_clone / record["log"]).read_bytes()
    assert hashlib.sha256(log_bytes).hexdigest() == record["log_sha256"]
    failing = [step["name"] for step in record["steps"] if step["exit"] != 0]
    assert record["green"] is True and not failing, f"CI-local not green; failing steps: {failing}"
