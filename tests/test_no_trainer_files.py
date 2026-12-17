"""Separation check: no planting material in git (Phase 3, task 3.14; DESIGN §10; D7).

Checks the tracked files of this repo and of the open-foundry fork. No path may match the forbidden
pattern, except the allow-list below. No tracked file may contain a seed assignment. Matches are
reported by file name only, so a leaked value is never printed.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
OPEN_FOUNDRY = REPO / "platform" / "open-foundry"

FORBIDDEN_PATH = re.compile(r"(^|/)trainer/|answer_key|plant_seed|planted_value|ct_trainer")
ALLOWED_PATHS = frozenset(
    {
        "infra/postgres/migrations/0009_trainer.sql",
        "tests/test_no_trainer_files.py",
        "tests/smoke/test_trainer_schema_live.py",
        ".gitleaks.toml",
    }
)
ALLOWED_PREFIXES = ("docs/",)

# Split literals: this file must not contain the search patterns it looks for.
SEED_ASSIGNMENTS = (
    "CT_PLANT_SEED_(PUBLIC|HIDDEN)" + "=" + r"\S",
    "CT_SYNTH_SEED" + "=" + r"\S",
)


def _allowed(path: str) -> bool:
    return path in ALLOWED_PATHS or path.startswith(ALLOWED_PREFIXES)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    argv = ["git", "-C", str(repo), *args]
    return subprocess.run(argv, capture_output=True, check=False)  # noqa: S603 - fixed argv


def _tracked_paths(repo: Path) -> list[str]:
    result = _git(repo, "ls-files", "-z")
    assert result.returncode == 0, f"git ls-files failed in {repo}"
    return [p for p in result.stdout.decode("utf-8").split("\0") if p]


@pytest.mark.parametrize("repo", [REPO, OPEN_FOUNDRY], ids=["learner", "open-foundry"])
def test_no_trainer_paths_are_tracked(repo: Path) -> None:
    offenders = [p for p in _tracked_paths(repo) if FORBIDDEN_PATH.search(p) and not _allowed(p)]
    assert offenders == []


@pytest.mark.parametrize("repo", [REPO, OPEN_FOUNDRY], ids=["learner", "open-foundry"])
@pytest.mark.parametrize("pattern", SEED_ASSIGNMENTS)
def test_no_seed_assignment_is_tracked(repo: Path, pattern: str) -> None:
    # `git grep -l` exits 1 when nothing matches and prints only the file names of any match.
    result = _git(repo, "grep", "-l", "-E", pattern)
    assert result.returncode == 1, f"seed assignment found in: {result.stdout.decode('utf-8')}"
    assert result.stdout == b""
