"""Tests for infra/scripts/env_set.py (task 3.18, spec section 7.1).

The script writes secrets to a .env file. The tests use a temporary file, never the repo's .env,
and check that no value ever reaches stdout or stderr.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "env_set.py"


def _run(
    env_file: Path, payload: object, *extra: str, raw: str | None = None
) -> subprocess.CompletedProcess[str]:
    stdin = raw if raw is not None else json.dumps(payload)
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter and this script
        [sys.executable, str(SCRIPT), "--file", str(env_file), *extra],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def test_keeps_other_lines_and_replaces_existing_value(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# local settings\nPG_HOST=localhost\nERPNEXT_SITE=erp.localhost\n\nOTHER=keep\n",
        encoding="utf-8",
    )
    result = _run(env_file, {"ERPNEXT_SITE": "new.localhost", "NEW_SECRET": "s3cr3t-value"})
    assert result.returncode == 0, result.stderr
    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# local settings"
    assert lines[1] == "PG_HOST=localhost"
    assert lines[2] == "ERPNEXT_SITE=new.localhost"
    assert lines[3] == ""
    assert lines[4] == "OTHER=keep"
    assert lines[5] == "NEW_SECRET=s3cr3t-value"


def test_creates_missing_file_with_owner_only_mode(tmp_path: Path) -> None:
    if os.name == "nt":
        return  # POSIX mode bits only
    env_file = tmp_path / ".env"
    result = _run(env_file, {"CT_TEST_ONE": "value-one"})
    assert result.returncode == 0, result.stderr
    assert env_file.read_text(encoding="utf-8") == "CT_TEST_ONE=value-one\n"
    assert (env_file.stat().st_mode & 0o777) == 0o600


def test_prints_names_only_never_values(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    secret = "Zq9xTopSecretValue7"  # noqa: S105 - fake test value, never a real secret
    result = _run(env_file, {"CT_ALPHA": secret, "CT_BETA": "another-secret-value"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == "set: CT_ALPHA CT_BETA\n"
    assert secret not in result.stdout
    assert secret not in result.stderr
    assert "another-secret-value" not in result.stdout


def test_prefix_is_prepended_to_every_name(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    result = _run(env_file, {"PW": "value-pw"}, "--prefix", "ERPNEXT_CT_SCRATCH_1_ADMIN_")
    assert result.returncode == 0, result.stderr
    assert env_file.read_text(encoding="utf-8") == "ERPNEXT_CT_SCRATCH_1_ADMIN_PW=value-pw\n"
    assert result.stdout == "set: ERPNEXT_CT_SCRATCH_1_ADMIN_PW\n"


def test_bad_name_refused_and_nothing_written(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("KEEP=1\n", encoding="utf-8")
    result = _run(env_file, {"lower_case": "x"})
    assert result.returncode != 0
    assert env_file.read_text(encoding="utf-8") == "KEEP=1\n"


def test_value_with_newline_refused(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    result = _run(env_file, {"CT_GAMMA": "line1\nline2"})
    assert result.returncode != 0
    assert not env_file.exists()


def test_stdin_must_be_a_json_object_of_strings(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    assert _run(env_file, ["not", "an", "object"]).returncode != 0
    assert _run(env_file, {"CT_DELTA": 42}).returncode != 0
    assert not env_file.exists()
