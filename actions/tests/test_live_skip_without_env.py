"""A fresh clone has no .env: the live migration checks are skipped with a reason, never errors.

The check runs pytest on the live modules in a child process with CT_ENV_FILE pointed at a file
that does not exist (as in a clone without .env) and CT_ACTIONS_SCRATCH=1, so even the gated live
tests reach their fixture. Nothing here starts docker or touches a database: every fixture skips
before its first psql call.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
LIVE_MODULES = (
    "test_migration_0012.py",
    "test_migration_0013.py",
    "test_migration_0014.py",
    "test_migration_0017.py",
    "test_hold_mirror_live.py",
)


def test_live_modules_skip_with_a_reason_when_the_env_file_is_absent(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "CT_ENV_FILE": str(tmp_path / "absent.env"),
        "CT_ACTIONS_SCRATCH": "1",
    }
    done = subprocess.run(  # noqa: S603 - fixed argv: this interpreter running pytest
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "-rs",
            *(str(HERE / name) for name in LIVE_MODULES),
        ],
        cwd=REPO,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    tail = done.stdout[-1500:]
    assert done.returncode == 0, tail
    assert " error" not in tail, tail
    assert "skipped" in tail, tail
    assert "no env file at" in done.stdout, tail
