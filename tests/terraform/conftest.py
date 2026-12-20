"""Offline Terraform plans for the Phase 9 plan tests (task 9.7, PHASE_9_PLAN D4, gate G9.3).

Each topology is planned once per session in infra/terraform/envs/staging with dummy AWS keys and
offline.tfvars (offline = true), then read back with `terraform show -json`. No AWS call is made:
the environment strips every AWS_* variable and points the shared config and credentials files at
paths that do not exist, so no profile or real credential is read. Without terraform on PATH the
tests skip with a reason.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_DIR = REPO_ROOT / "infra" / "terraform" / "envs" / "staging"
TOPOLOGIES = ("single", "cohort")
# Names that could make Terraform pick up real credentials, a profile, or extra variables.
_STRIPPED_PREFIXES = ("AWS_", "TF_VAR_", "TF_CLI_ARGS")


def offline_env(home: Path) -> dict[str, str]:
    """Environment for a credential-free plan: dummy keys, no shared config, no metadata lookup."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_PREFIXES)}
    env.update(
        {
            "AWS_ACCESS_KEY_ID": "dummy",
            "AWS_SECRET_ACCESS_KEY": "dummy",
            "AWS_DEFAULT_REGION": "ap-south-1",
            "AWS_CONFIG_FILE": str(home / "no-such-config"),
            "AWS_SHARED_CREDENTIALS_FILE": str(home / "no-such-credentials"),
            "AWS_EC2_METADATA_DISABLED": "true",
            "CHECKPOINT_DISABLE": "1",
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
        }
    )
    return env


def _terraform(binary: str, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    # Fixed argv: the terraform binary found on PATH, then its own subcommand and flags.
    return subprocess.run(  # noqa: S603
        [binary, f"-chdir={ENV_DIR}", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        timeout=900,
        check=False,
    )


def _checked(result: subprocess.CompletedProcess[str], step: str) -> None:
    if result.returncode != 0:
        tail = result.stderr[-1500:]
        pytest.fail(f"terraform {step} failed (exit {result.returncode}):\n{tail}")


def _plan_and_show(
    binary: str, env: dict[str, str], out_dir: Path, topology: str
) -> dict[str, Any]:
    plan_file = out_dir / f"{topology}.tfplan"
    args = ["plan", "-input=false", "-no-color", "-var-file=offline.tfvars", f"-out={plan_file}"]
    if topology != "single":
        args.append(f"-var=topology={topology}")
    _checked(_terraform(binary, env, *args), f"plan ({topology})")
    shown = _terraform(binary, env, "show", "-json", str(plan_file))
    _checked(shown, f"show -json ({topology})")
    plan: dict[str, Any] = json.loads(shown.stdout)
    return plan


@pytest.fixture(scope="session")
def terraform_bin() -> str:
    found = shutil.which("terraform")
    if found is None:
        pytest.skip("terraform is not on PATH; the offline plan tests need terraform >= 1.6")
    return found


@pytest.fixture(scope="session")
def tf_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    return offline_env(tmp_path_factory.mktemp("no-aws"))


@pytest.fixture(scope="session")
def plans(
    terraform_bin: str, tf_env: dict[str, str], tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    """Both topologies, planned and shown once per session."""
    _checked(
        _terraform(terraform_bin, tf_env, "init", "-backend=false", "-input=false", "-no-color"),
        "init",
    )
    out_dir = tmp_path_factory.mktemp("tfplan")
    return {t: _plan_and_show(terraform_bin, tf_env, out_dir, t) for t in TOPOLOGIES}


@pytest.fixture(params=TOPOLOGIES)
def topology(request: pytest.FixtureRequest) -> str:
    """Each property test runs once per topology; the value names the plan to read."""
    name: str = request.param
    return name
