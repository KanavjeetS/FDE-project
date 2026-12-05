"""Tests for infra/scripts/wait_stack.sh.

`docker compose up --wait` counts one-shot jobs that exit 0 as failures, so the Makefile
brings the stack up detached and calls wait_stack.sh instead. These tests use a fake
`docker` on PATH, so they run without Docker.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "scripts" / "wait_stack.sh"

FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys
states = json.load(open(os.environ["FAKE_DOCKER_STATES"]))
args = sys.argv[1:]
assert args[0] == "inspect", args
fmt = args[2]
name = args[3]
svc = states.get(name)
if svc is None:
    sys.exit(1)
if "ExitCode" in fmt:
    print(svc.get("exit", 0))
elif "Health" in fmt:
    print(svc.get("health", "none"))
elif "State.Status" in fmt:
    print(svc.get("status", "running"))
elif "RestartCount" in fmt:
    n = svc.get("restarts", 0)
    if svc.get("loop"):
        svc["restarts"] = n + 1
        json.dump(states, open(os.environ["FAKE_DOCKER_STATES"], "w"))
    print(n)
else:
    sys.exit(2)
"""


@pytest.fixture
def fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    return bin_dir, tmp_path / "states.json"


def run_wait(
    fake: tuple[Path, Path],
    states: dict[str, dict[str, object]],
    *args: str,
) -> subprocess.CompletedProcess[str]:
    bin_dir, states_file = fake
    states_file.write_text(json.dumps(states), encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["FAKE_DOCKER_STATES"] = str(states_file)
    env["WAIT_POLL_SECONDS"] = "0"
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_healthy_service_and_successful_job_pass(fake_docker: tuple[Path, Path]) -> None:
    states = {
        "ct-postgres-1": {"status": "running", "health": "healthy"},
        "ct-create-bucket-1": {"status": "exited", "exit": 0},
    }
    result = run_wait(fake_docker, states, "30", "healthy:postgres", "exit0:create-bucket")
    assert result.returncode == 0, result.stderr
    assert "stack ready" in result.stdout


def test_running_service_without_healthcheck_passes(fake_docker: tuple[Path, Path]) -> None:
    states = {"ct-frontend-1": {"status": "running", "health": "none"}}
    result = run_wait(fake_docker, states, "30", "healthy:frontend")
    assert result.returncode == 0, result.stderr


def test_one_shot_job_that_fails_is_reported(fake_docker: tuple[Path, Path]) -> None:
    states = {"ct-create-site-1": {"status": "exited", "exit": 1}}
    result = run_wait(fake_docker, states, "30", "exit0:create-site")
    assert result.returncode == 1
    assert "create-site exited with 1" in result.stderr


def test_unhealthy_service_times_out(fake_docker: tuple[Path, Path]) -> None:
    states = {"ct-db-1": {"status": "running", "health": "starting"}}
    result = run_wait(fake_docker, states, "0", "healthy:db")
    assert result.returncode == 1
    assert "timeout waiting for db" in result.stderr


def test_missing_container_times_out(fake_docker: tuple[Path, Path]) -> None:
    result = run_wait(fake_docker, {}, "0", "running:websocket")
    assert result.returncode == 1
    assert "timeout waiting for websocket" in result.stderr


def test_unknown_kind_is_rejected(fake_docker: tuple[Path, Path]) -> None:
    result = run_wait(fake_docker, {}, "30", "bogus:postgres")
    assert result.returncode == 2
    assert "unknown kind" in result.stderr


def test_service_that_exits_fails_at_once(fake_docker: tuple[Path, Path]) -> None:
    states = {"ct-db-1": {"status": "exited", "exit": 137}}
    result = run_wait(fake_docker, states, "600", "healthy:db")
    assert result.returncode == 1
    assert "db exited with 137" in result.stderr


def test_crash_loop_fails_before_the_timeout(fake_docker: tuple[Path, Path]) -> None:
    # The restart count rises on every poll, as it does for a container that crashes in a loop.
    states = {"ct-api-gateway-1": {"status": "running", "health": "starting", "loop": True}}
    result = run_wait(fake_docker, states, "600", "healthy:api-gateway")
    assert result.returncode == 1
    assert "api-gateway keeps restarting" in result.stderr


def test_restarts_that_stop_do_not_fail_the_wait(fake_docker: tuple[Path, Path]) -> None:
    # A container that restarted once before the wait began is not a crash loop.
    states = {"ct-db-1": {"status": "running", "health": "healthy", "restarts": 4}}
    result = run_wait(fake_docker, states, "30", "healthy:db")
    assert result.returncode == 0, result.stderr
