"""Static tests for the CT_SITE_SUFFIX option of infra/scripts/reset_learner.sh (Phase 9, task 9.5).

The script refuses a bad site name before it touches anything. These tests pass a disk-guard
threshold no machine can meet, so an accepted name stops at the disk guard (exit 3), before any
restore, rotation or .env write. Nothing here reaches Docker or a database.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "scripts" / "reset_learner.sh"
UNMEETABLE_FREE_GB = "100000000"


def _run(site: str, suffix: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "CT_SITE_SUFFIX"}
    env["CT_MIN_FREE_GB"] = UNMEETABLE_FREE_GB
    if suffix is not None:
        env["CT_SITE_SUFFIX"] = suffix
    return subprocess.run(
        ["bash", str(SCRIPT), site, "golden"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_unset_suffix_accepts_localhost_sites() -> None:
    result = _run("learner1.localhost", None)
    assert result.returncode == 3, result.stderr  # passed the name check, stopped at the disk guard
    assert "only" in result.stderr


def test_unset_suffix_refuses_other_domains_with_the_old_message() -> None:
    result = _run("learner1.example.org", None)
    assert result.returncode == 2
    assert "SITE must match ^learner[0-9]+\\.localhost$" in result.stderr


def test_empty_suffix_behaves_as_unset() -> None:
    result = _run("learner1.localhost", "")
    assert result.returncode == 3, result.stderr


def test_custom_suffix_accepts_its_own_sites() -> None:
    result = _run("learner7.example.org", "example.org")
    assert result.returncode == 3, result.stderr


def test_custom_suffix_refuses_localhost_sites() -> None:
    result = _run("learner7.localhost", "example.org")
    assert result.returncode == 2
    assert "SITE must match" in result.stderr


@pytest.mark.parametrize(
    "site",
    [
        "learnerX.example.org",
        "learner1example.org",
        "learner1.exaXmple.org",
        "learner1.sub.example.org",
    ],
)
def test_custom_suffix_match_is_exact_and_dots_are_literal(site: str) -> None:
    result = _run(site, "exa.mple.org" if "exaXmple" in site else "example.org")
    assert result.returncode == 2


def test_dot_in_suffix_is_literal() -> None:
    # The dot in "exa.mple" must not match any character.
    assert _run("learner1.exaXmple", "exa.mple").returncode == 2
    assert _run("learner1.exa.mple", "exa.mple").returncode == 3


@pytest.mark.parametrize("suffix", ["bad suffix", "evil;rm", "Upper.case", "-leading.org", "a..b"])
def test_malformed_suffix_is_refused_before_anything_runs(suffix: str) -> None:
    result = _run("learner1.localhost", suffix)
    assert result.returncode == 2
    assert "CT_SITE_SUFFIX" in result.stderr
