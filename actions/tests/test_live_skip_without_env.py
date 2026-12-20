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

import pytest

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
    # The learner starter drops some of these modules (the 0012 grants are learner-built).
    present = [HERE / name for name in LIVE_MODULES if (HERE / name).is_file()]
    if not present:
        pytest.skip("none of the live modules is in this checkout")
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
            *(str(path) for path in present),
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
    migrations = any(path.name.startswith("test_migration_") for path in present)
    # Exit 5 (nothing collected) is a module-level skip; it is accepted only in the starter case.
    assert done.returncode == 0 or (not migrations and done.returncode == 5), tail
    assert " error" not in tail, tail
    assert "skipped" in tail, tail
    # In the learner starter the migration modules are withheld and the remaining live module is
    # skipped as a learner TODO before its env fixture runs; elsewhere the env skip must show.
    if migrations:
        assert "no env file at" in done.stdout, tail
