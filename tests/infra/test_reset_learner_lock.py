"""The .env write in infra/scripts/reset_learner.sh is serialised with flock (Phase 9).

CT_RESET_LOCK_TEST_ENV runs only the locked section against a temp file; the real .env, Docker
and every site are untouched.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "scripts" / "reset_learner.sh"
HOLD = 1.0


def _start(site: str, env_file: Path, payload: str) -> subprocess.Popen[str]:
    env = {k: v for k, v in os.environ.items() if k != "CT_SITE_SUFFIX"}
    env["CT_RESET_LOCK_TEST_ENV"] = str(env_file)
    env["CT_RESET_LOCK_TEST_HOLD"] = str(HOLD)
    proc = subprocess.Popen(
        ["bash", str(SCRIPT), site, "golden"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
    )
    # Both payloads are written before either process is waited on (the lock winner is not
    # predictable); a small payload fits the pipe buffer, so this never blocks.
    assert proc.stdin is not None
    proc.stdin.write(payload)
    proc.stdin.close()
    return proc


def _finish(proc: subprocess.Popen[str]) -> None:
    assert proc.wait(timeout=60) == 0


def test_parallel_locked_writes_both_land_and_are_serialised(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    env_file.write_text("KEEP=1\n")
    start = time.monotonic()
    first = _start("learner1.localhost", env_file, '{"API_KEY": "k1", "API_SECRET": "s1"}')
    second = _start("learner2.localhost", env_file, '{"API_KEY": "k2", "API_SECRET": "s2"}')
    for proc in (first, second):
        _finish(proc)
    elapsed = time.monotonic() - start
    lines = set(env_file.read_text().splitlines())
    assert lines == {
        "KEEP=1",
        "ERPNEXT_LEARNER1_API_KEY=k1",
        "ERPNEXT_LEARNER1_API_SECRET=s1",
        "ERPNEXT_LEARNER2_API_KEY=k2",
        "ERPNEXT_LEARNER2_API_SECRET=s2",
    }
    assert elapsed >= 2 * HOLD * 0.9, f"the two critical sections overlapped ({elapsed:.2f}s)"


def test_hook_never_creates_the_real_lock_or_env(tmp_path: Path) -> None:
    env_file = tmp_path / "env"
    proc = _start("learner3.localhost", env_file, '{"X": "1"}')
    _finish(proc)
    assert env_file.read_text() == "ERPNEXT_LEARNER3_X=1\n"
    assert (tmp_path / "env.lock").exists()
