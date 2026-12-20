"""Static tests for the CT_SITE_SUFFIX option of infra/scripts/new_site.sh (Phase 9).

CT_NEW_SITE_DRY_RUN=1 makes the script stop right after the name check and print the derived
SLUG, so no test reaches .env, Docker or a database and no site is ever created.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "scripts" / "new_site.sh"


def _run(site: str, suffix: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "CT_SITE_SUFFIX"}
    env["CT_NEW_SITE_DRY_RUN"] = "1"
    if suffix is not None:
        env["CT_SITE_SUFFIX"] = suffix
    return subprocess.run(
        ["bash", str(SCRIPT), site],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_unset_suffix_accepts_localhost_and_strips_it_for_the_slug() -> None:
    result = _run("learner-1.localhost", None)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "new_site: dry run SLUG=LEARNER_1"


def test_unset_suffix_refuses_other_domains_with_the_old_message() -> None:
    result = _run("learner1.example.org", None)
    assert result.returncode == 2
    assert "SITE must match ^[a-z0-9-]+\\.localhost$" in result.stderr


def test_empty_suffix_behaves_as_unset() -> None:
    assert _run("learner1.localhost", "").returncode == 0
    assert _run("learner1.example.org", "").returncode == 2


def test_custom_suffix_accepts_its_sites_and_strips_it_for_the_slug() -> None:
    result = _run("learner7.example.org", "example.org")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "new_site: dry run SLUG=LEARNER7"


def test_custom_suffix_refuses_localhost_sites() -> None:
    result = _run("learner7.localhost", "example.org")
    assert result.returncode == 2
    assert "SITE must match" in result.stderr


@pytest.mark.parametrize("site", ["learner1example.org", "learner1.exaXmple", ".example.org"])
def test_dot_in_suffix_is_literal_and_match_is_exact(site: str) -> None:
    assert _run(site, "exa.mple" if "exaXmple" in site else "example.org").returncode == 2


def test_bad_suffix_is_refused() -> None:
    result = _run("learner1.Bad_Suffix", "Bad_Suffix")
    assert result.returncode == 2
    assert "CT_SITE_SUFFIX" in result.stderr
