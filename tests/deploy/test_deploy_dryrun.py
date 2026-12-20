"""Dry-run tests for infra/deploy/*.sh (Phase 9, task 9.8, ADR-24 D5).

Each script runs with --dry-run and a fake environment. A stub `aws` on PATH records any call and
fails, proving dry-run never reaches AWS. No secret value may appear in stdout or stderr.
"""

# ruff: noqa: S105, S603, S607
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY = REPO_ROOT / "infra" / "deploy"
SHA = "a" * 40
SECRET_VALUE = "s3cr3t-VALUE-do-not-leak-9f8e7d"
INSTANCES = "i-0aaa111 i-0bbb222"
BUCKET = "ct-staging-artifacts-000000000000"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


def secret_names() -> list[str]:
    text = (REPO_ROOT / "infra" / "terraform" / "variables.tf").read_text(encoding="utf-8")
    block = text.split('variable "secret_names"', 1)[1].split("default", 1)[1]
    return re.findall(r'"([A-Z][A-Z0-9_]+)"', block.split("]", 1)[0])


@pytest.fixture
def sandbox(tmp_path: Path) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "aws-called"
    stub = bin_dir / "aws"
    stub.write_text(f'#!/bin/sh\necho "$@" >> "{marker}"\nexit 99\n', encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    ci = tmp_path / "ci-local"
    ci.mkdir()
    return {"bin": bin_dir, "marker": marker, "ci": ci}


def run(
    script: str, sandbox: dict[str, Path], *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    merged = {k: v for k, v in os.environ.items() if k not in secret_names()}
    merged.pop("CT_CI_VERIFIED", None)
    merged.update(
        {
            "PATH": f"{sandbox['bin']}:{merged['PATH']}",
            "CT_INSTANCE_IDS": INSTANCES,
            "CT_ARTIFACTS_BUCKET": BUCKET,
            "CT_DEPLOY_SHA": SHA,
            "CT_CI_LOCAL_DIR": str(sandbox["ci"]),
        }
    )
    merged.update(env or {})
    return subprocess.run(
        ["bash", str(DEPLOY / script), *args],
        capture_output=True,
        text=True,
        env=merged,
        cwd=REPO_ROOT,
        timeout=60,
        check=False,
    )


def write_record(sandbox: dict[str, Path], green: bool) -> None:
    (sandbox["ci"] / f"{SHA}.json").write_text(
        json.dumps({"sha": SHA, "green": green}), encoding="utf-8"
    )


def all_secrets() -> dict[str, str]:
    return {name: f"{SECRET_VALUE}-{name}" for name in secret_names()}


def assert_clean(proc: subprocess.CompletedProcess[str], sandbox: dict[str, Path]) -> None:
    assert SECRET_VALUE not in proc.stdout + proc.stderr
    assert not sandbox["marker"].exists(), "dry-run must never call aws"


# ---------------------------------------------------------------- deploy.sh


def test_deploy_refuses_without_ci_record(sandbox: dict[str, Path]) -> None:
    proc = run("deploy.sh", sandbox, "staging", "--dry-run")
    assert proc.returncode != 0
    assert "no CI record" in proc.stderr
    assert not sandbox["marker"].exists()


def test_deploy_refuses_red_record(sandbox: dict[str, Path]) -> None:
    write_record(sandbox, green=False)
    proc = run("deploy.sh", sandbox, "staging", "--dry-run")
    assert proc.returncode != 0
    assert "not green" in proc.stderr


def test_deploy_dry_run_prints_commands(sandbox: dict[str, Path]) -> None:
    write_record(sandbox, green=True)
    proc = run("deploy.sh", sandbox, "staging", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert f"s3://{BUCKET}/releases/{SHA}.tar.gz" in out
    assert "aws s3 cp" in out
    assert "--sse AES256" in out
    assert "git ls-files --recurse-submodules" in out
    for instance in INSTANCES.split():
        assert f"--instance-ids {instance}" in out
    assert "AWS-RunShellScript" in out
    assert "host_release.sh" in out
    assert "--region ap-south-1" in out
    assert_clean(proc, sandbox)


def test_deploy_ci_verified_skips_record(sandbox: dict[str, Path]) -> None:
    proc = run("deploy.sh", sandbox, "staging", "--dry-run", env={"CT_CI_VERIFIED": "1"})
    assert proc.returncode == 0, proc.stderr
    assert "CT_CI_VERIFIED=1" in proc.stdout


def test_deploy_rejects_prod(sandbox: dict[str, Path]) -> None:
    write_record(sandbox, green=True)
    proc = run("deploy.sh", sandbox, "prod", "--dry-run")
    assert proc.returncode != 0
    assert "prod is not built" in proc.stderr


# ---------------------------------------------------------------- host_release.sh


def test_host_release_dry_run(sandbox: dict[str, Path]) -> None:
    proc = run("host_release.sh", sandbox, SHA, "--dry-run", env=all_secrets())
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert f"/opt/ct/releases/{SHA}" in out
    assert "get-parameters-by-path" in out
    assert "--with-decryption" in out
    assert "docker compose" in out or "docker\\ compose" in out
    assert "--profile core" in out and "--profile erp" in out
    assert "erpnext/build.sh" in out
    assert "DEPLOYED_SHA" in out
    assert_clean(proc, sandbox)


def test_host_release_skips_erp_build_on_app_host(sandbox: dict[str, Path]) -> None:
    proc = run("host_release.sh", sandbox, SHA, "--dry-run", env={"CT_PROFILES": "core,app"})
    assert proc.returncode == 0, proc.stderr
    assert "erpnext/build.sh" not in proc.stdout
    assert "--profile app" in proc.stdout


def test_host_release_requires_sha(sandbox: dict[str, Path]) -> None:
    proc = run("host_release.sh", sandbox, "--dry-run")
    assert proc.returncode == 2


# ---------------------------------------------------------------- push_secrets.sh


def test_push_secrets_dry_run_redacts(sandbox: dict[str, Path]) -> None:
    proc = run("push_secrets.sh", sandbox, "staging", "--dry-run", env=all_secrets())
    assert proc.returncode == 0, proc.stderr
    for name in secret_names():
        assert f"Name=/ct/staging/{name}" in proc.stdout
    assert proc.stdout.count("<redacted>") == len(secret_names())
    assert "file:///dev/stdin" in proc.stdout
    assert_clean(proc, sandbox)


def test_push_secrets_refuses_empty_value(sandbox: dict[str, Path]) -> None:
    env = all_secrets()
    env["ACTIONS_TOKEN"] = ""
    proc = run("push_secrets.sh", sandbox, "staging", "--dry-run", env=env)
    assert proc.returncode != 0
    assert "ACTIONS_TOKEN" in proc.stderr
    assert SECRET_VALUE not in proc.stdout + proc.stderr


def test_push_secrets_refuses_unset_value(sandbox: dict[str, Path]) -> None:
    env = all_secrets()
    del env["PG_PASSWORD"]
    proc = run("push_secrets.sh", sandbox, "--dry-run", env=env)
    assert proc.returncode != 0
    assert "PG_PASSWORD" in proc.stderr
    assert "Name=" not in proc.stdout


def test_push_secrets_only_and_unknown_name(sandbox: dict[str, Path]) -> None:
    ok = run(
        "push_secrets.sh",
        sandbox,
        "--dry-run",
        "--only",
        "PG_PASSWORD",
        env={"PG_PASSWORD": SECRET_VALUE},
    )
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.count("<redacted>") == 1
    assert SECRET_VALUE not in ok.stdout + ok.stderr
    bad = run("push_secrets.sh", sandbox, "--dry-run", "--only", "NOT_A_SECRET")
    assert bad.returncode != 0
    assert "not a managed secret" in bad.stderr


def test_push_secrets_names_match_terraform() -> None:
    script = (DEPLOY / "push_secrets.sh").read_text(encoding="utf-8")
    block = script.split("SECRET_NAMES=(", 1)[1].split(")", 1)[0]
    assert sorted(block.split()) == sorted(secret_names())
    assert len(secret_names()) >= 11


def test_push_secrets_never_puts_value_in_argv() -> None:
    script = (DEPLOY / "push_secrets.sh").read_text(encoding="utf-8")
    assert "--value" not in script
    assert "file:///dev/stdin" in script


# ---------------------------------------------------------------- smoke.sh / stop_start.sh


def test_smoke_dry_run(sandbox: dict[str, Path]) -> None:
    proc = run("smoke.sh", sandbox, "staging", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert "aws ssm send-command" in proc.stdout
    assert "DEPLOYED_SHA" in proc.stdout
    assert "health=unhealthy" in proc.stdout
    for instance in INSTANCES.split():
        assert instance in proc.stdout
    assert_clean(proc, sandbox)


@pytest.mark.parametrize(
    ("action", "verb", "waiter"),
    [
        ("stop", "stop-instances", "instance-stopped"),
        ("start", "start-instances", "instance-status-ok"),
    ],
)
def test_stop_start_dry_run(sandbox: dict[str, Path], action: str, verb: str, waiter: str) -> None:
    proc = run("stop_start.sh", sandbox, action, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert f"aws ec2 {verb}" in proc.stdout
    assert waiter in proc.stdout
    assert "i-0aaa111 i-0bbb222" in proc.stdout
    assert_clean(proc, sandbox)


def test_stop_start_rejects_bad_action(sandbox: dict[str, Path]) -> None:
    proc = run("stop_start.sh", sandbox, "restart", "--dry-run")
    assert proc.returncode != 0
    assert "stop or start" in proc.stderr


# ---------------------------------------------------------------- hygiene


def test_all_scripts_strict_mode_and_dry_run() -> None:
    for name in ("deploy.sh", "host_release.sh", "push_secrets.sh", "smoke.sh", "stop_start.sh"):
        text = (DEPLOY / name).read_text(encoding="utf-8")
        assert "set -euo pipefail" in text, name
        assert "--dry-run" in text or "DRY_RUN" in text, name


def test_destroy_notes_cover_prevent_destroy() -> None:
    text = (DEPLOY / "DESTROY.md").read_text(encoding="utf-8")
    assert "prevent_destroy" in text and "versions" in text


def test_shellcheck_clean() -> None:
    uvx = shutil.which("uvx") or str(Path.home() / ".local" / "bin" / "uvx")
    if not Path(uvx).exists():
        pytest.skip("uvx not available")
    scripts = [str(p) for p in sorted(DEPLOY.glob("*.sh"))]
    try:
        proc = subprocess.run(
            [uvx, "--from", "shellcheck-py", "shellcheck", "-x", *scripts],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.skip("shellcheck download timed out")
    if (
        proc.returncode != 0
        and "No such" in proc.stderr + proc.stdout
        and "shellcheck" in proc.stderr
    ):
        pytest.skip("shellcheck not installable")
    assert proc.returncode == 0, proc.stdout + proc.stderr
