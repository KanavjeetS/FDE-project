"""Static tests for infra/scripts/provision_learners.sh (Phase 9, task 9.5).

The real reset_learner.sh is replaced by a stub (CT_PROVISION_RESET_SCRIPT) that only logs its
arguments, so no site is created, restored or rotated and .env is never written.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROVISION = ROOT / "infra" / "scripts" / "provision_learners.sh"


def _stub(tmp_path: Path, fail_on: int | None = None) -> tuple[Path, Path]:
    log = tmp_path / "calls.log"
    stub = tmp_path / "reset_stub.sh"
    fail_clause = (
        f'if [ "$1" = "learner{fail_on}.${{CT_SITE_SUFFIX:-localhost}}" ]; then exit 7; fi\n'
        if fail_on is not None
        else ""
    )
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'printf \'%s %s %s\\n\' "$1" "$2" "${{CT_SITE_SUFFIX:-unset}}" >> "{log}"\n'
        + fail_clause
        + "exit 0\n",
        encoding="utf-8",
    )
    return stub, log


def _run(
    args: list[str], stub: Path, suffix: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "CT_SITE_SUFFIX"}
    env["CT_PROVISION_RESET_SCRIPT"] = str(stub)
    if suffix is not None:
        env["CT_SITE_SUFFIX"] = suffix
    return subprocess.run(
        ["bash", str(PROVISION), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_provisions_learner1_to_n_in_order(tmp_path: Path) -> None:
    stub, log = _stub(tmp_path)
    result = _run(["3"], stub)
    assert result.returncode == 0, result.stderr
    # The resolved suffix (localhost when unset) is handed to every reset.
    assert log.read_text(encoding="utf-8").splitlines() == [
        "learner1.localhost golden localhost",
        "learner2.localhost golden localhost",
        "learner3.localhost golden localhost",
    ]


def test_custom_suffix_is_passed_to_each_reset(tmp_path: Path) -> None:
    stub, log = _stub(tmp_path)
    result = _run(["2"], stub, suffix="example.org")
    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "learner1.example.org golden example.org",
        "learner2.example.org golden example.org",
    ]


def test_stops_at_the_first_failed_reset(tmp_path: Path) -> None:
    stub, log = _stub(tmp_path, fail_on=2)
    result = _run(["4"], stub)
    assert result.returncode == 1
    assert "learner2.localhost failed; stopped" in result.stderr
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2


@pytest.mark.parametrize("bad", ["", "0", "1000", "abc", "-1", "3.5", "007x"])
def test_refuses_bad_site_counts_before_any_reset(tmp_path: Path, bad: str) -> None:
    stub, log = _stub(tmp_path)
    args = [bad] if bad else []
    result = _run(args, stub)
    assert result.returncode == 2
    assert not log.exists()


def test_refuses_extra_arguments(tmp_path: Path) -> None:
    stub, log = _stub(tmp_path)
    result = _run(["2", "4"], stub)
    assert result.returncode == 2
    assert not log.exists()


@pytest.mark.parametrize("suffix", ["bad suffix", "evil;rm", "Upper.case", "a..b"])
def test_refuses_malformed_suffix_before_any_reset(tmp_path: Path, suffix: str) -> None:
    stub, log = _stub(tmp_path)
    result = _run(["2"], stub, suffix=suffix)
    assert result.returncode == 2
    assert "CT_SITE_SUFFIX" in result.stderr
    assert not log.exists()
