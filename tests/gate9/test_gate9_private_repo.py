"""G9.9 (answer key private): trainer repo is PRIVATE; learner repo has no answer key.

Read-only: `gh repo view` and `git` on the local repo. The gh checks skip with a reason when gh is
not authenticated. `trainer/` is its own git repo and is never read here; answer_key* is never
opened. The trainer repo name is the one on GitHub (`fde-project-trainer`). PHASE_9_PLAN and the
Makefile check-private name `FDE-trainer`, which does not resolve.
"""

# ruff: noqa: S603
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TRAINER_REPO = "KanavjeetS/fde-project-trainer"


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=REPO_ROOT, capture_output=True, text=True, timeout=300, check=False
    )


def _require_gh() -> None:
    if shutil.which("gh") is None:
        pytest.skip("gh is not installed; cannot read the trainer repo visibility")
    if _run(["gh", "auth", "status"]).returncode != 0:
        pytest.skip("gh is not authenticated; cannot read the trainer repo visibility")


def _is_answer_key(path: str) -> bool:
    return any(part.startswith("answer_key") for part in Path(path).parts)


def test_g99_trainer_repo_is_private() -> None:
    """G9.9: gh reports the trainer repo visibility as PRIVATE."""
    _require_gh()
    result = _run(["gh", "repo", "view", TRAINER_REPO, "--json", "visibility", "-q", ".visibility"])
    assert result.returncode == 0, result.stderr[-500:]
    assert result.stdout.strip() == "PRIVATE", f"visibility is {result.stdout.strip()!r}"


def test_g99_learner_repo_tracks_no_answer_key() -> None:
    """G9.9: no tracked file of the learner repo is an answer_key* file."""
    result = _run(["git", "ls-files", "-z"])
    assert result.returncode == 0, result.stderr[-500:]
    tracked = [p for p in result.stdout.split("\0") if p]
    offending = [p for p in tracked if _is_answer_key(p)]
    assert offending == [], f"tracked answer-key paths: {offending}"


def test_g99_learner_history_has_no_answer_key() -> None:
    """G9.9 (check-private): no commit in the learner repo history added an answer_key* path."""
    result = _run(["git", "log", "--all", "--name-only", "--format="])
    assert result.returncode == 0, result.stderr[-500:]
    offending = sorted({p for p in result.stdout.splitlines() if p and _is_answer_key(p)})
    assert offending == [], f"answer-key paths in history: {offending}"
