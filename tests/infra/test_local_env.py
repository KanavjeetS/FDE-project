"""Tests for infra/scripts/local_env.sh (`make env`).

The script must add keys that .env.example has and an existing .env lacks, keep every
value that is already set, fill LOCAL_SECRET_KEYS only when empty, and change nothing on
a second run. Each test copies the script into a temporary repo layout, so the real .env
is never touched.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "scripts" / "local_env.sh"

EXAMPLE = """# example, names and non-secret defaults only
LOCAL_SECRET_KEYS=PG_PASSWORD S3_SECRET_KEY
ERPNEXT_VERSION=v16.61.0
ERP_PORT=8080
PG_PASSWORD=
S3_SECRET_KEY=
ANTHROPIC_API_KEY=
"""


@pytest.fixture
def layout(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "infra" / "scripts").mkdir(parents=True)
    (root / "infra" / "scripts" / "local_env.sh").write_bytes(SCRIPT.read_bytes())
    (root / ".env.example").write_text(EXAMPLE, encoding="utf-8")
    return root


def run_env(root: Path) -> None:
    env = os.environ.copy()
    env.pop("ERP_PORT", None)
    result = subprocess.run(
        ["bash", str(root / "infra" / "scripts" / "local_env.sh")],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def read_env(root: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (root / ".env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    return values


def test_creates_env_and_fills_local_secrets(layout: Path) -> None:
    run_env(layout)
    values = read_env(layout)
    assert values["PG_PASSWORD"] != ""
    assert values["S3_SECRET_KEY"] != ""
    assert values["OPENFGA_STORE_ID"] == "pending-foundry-init"
    assert values["ANTHROPIC_API_KEY"] == ""


def test_adds_keys_missing_from_an_existing_env_and_keeps_values(layout: Path) -> None:
    (layout / ".env").write_text("PG_PASSWORD=keepme\nANTHROPIC_API_KEY=\n", encoding="utf-8")
    run_env(layout)
    values = read_env(layout)
    assert values["ERPNEXT_VERSION"] == "v16.61.0"
    assert values["ERP_PORT"] == "8080"
    assert values["PG_PASSWORD"] == "keepme"
    assert values["ANTHROPIC_API_KEY"] == ""


def test_second_run_changes_nothing(layout: Path) -> None:
    run_env(layout)
    first = (layout / ".env").read_text(encoding="utf-8")
    run_env(layout)
    assert (layout / ".env").read_text(encoding="utf-8") == first


def test_comment_left_in_a_value_counts_as_unset(layout: Path) -> None:
    (layout / ".env").write_text(
        "PG_PASSWORD=keepme\nOPENFGA_STORE_ID=     # filled by make foundry-init\n",
        encoding="utf-8",
    )
    run_env(layout)
    assert read_env(layout)["OPENFGA_STORE_ID"] == "pending-foundry-init"


def test_leaked_comment_is_reset_to_the_example_value(layout: Path) -> None:
    (layout / ".env").write_text(
        "PG_PASSWORD=keepme\nERP_PORT=  # old inline comment\nS3_SECRET_KEY=\n",
        encoding="utf-8",
    )
    run_env(layout)
    text = (layout / ".env").read_text(encoding="utf-8")
    assert "ERP_PORT=8080" in text.splitlines()
    assert "# old inline comment" not in text
    assert read_env(layout)["PG_PASSWORD"] == "keepme"


def test_example_values_have_no_inline_comments() -> None:
    # An inline comment after `KEY=` becomes part of the value, so put comments on their own line.
    offenders = []
    for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        value = line.partition("=")[2]
        if " #" in value or value.lstrip().startswith("#"):
            offenders.append(line.partition("=")[0])
    assert offenders == [], f"inline comments in .env.example values: {offenders}"


PHASE2_SECRET_KEYS = [
    "CT_PW_BUYER",
    "CT_PW_AP_CLERK",
    "CT_PW_AP_MANAGER",
    "CT_PW_AP_MANAGER_2",
    "CT_PW_APPROVER",
    "CT_PW_ANALYST",
    "CT_PW_ADMIN",
    "CT_PW_NOBODY",
    "CT_PW_FGA_ONLY",
    "CT_BRIDGE_CLIENT_SECRET",
    "ACTIONS_TOKEN",
    "CT_RECONCILE_PASSWORD",
]


def test_phase2_secrets_are_filled_distinct_and_never_printed(tmp_path: Path) -> None:
    # Runs the real .env.example, so a key dropped from LOCAL_SECRET_KEYS fails here.
    root = tmp_path / "repo"
    (root / "infra" / "scripts").mkdir(parents=True)
    (root / "infra" / "scripts" / "local_env.sh").write_bytes(SCRIPT.read_bytes())
    (root / ".env.example").write_bytes((REPO_ROOT / ".env.example").read_bytes())
    env = os.environ.copy()
    result = subprocess.run(
        ["bash", str(root / "infra" / "scripts" / "local_env.sh")],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    values = read_env(root)
    secrets = [values[key] for key in PHASE2_SECRET_KEYS]
    assert all(secret.isalnum() and len(secret) == 32 for secret in secrets)
    assert len(set(secrets)) == len(secrets)
    for key in PHASE2_SECRET_KEYS:
        assert f"filled {key}" in result.stdout
    for secret in secrets:
        assert secret not in result.stdout + result.stderr
    assert values["CT_ORG_IDS"] == "org.ct.fixture"
    assert values["ACTIONS_URL"] == "http://mock-actions:8099"
    assert values["CT_RECONCILE_USER"] == "ct_reconcile"
    assert values["POSTGRES_HOST"] == "127.0.0.1"


def test_existing_env_without_trailing_newline_gets_clean_lines(layout: Path) -> None:
    (layout / ".env").write_bytes(b"PG_PASSWORD=keepme")
    run_env(layout)
    lines = (layout / ".env").read_text(encoding="utf-8").splitlines()
    assert "PG_PASSWORD=keepme" in lines
    assert "ERPNEXT_VERSION=v16.61.0" in lines
