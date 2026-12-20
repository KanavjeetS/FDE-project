"""Gate 9 G9.10: the course pack (PHASE_9_PLAN D10).

Builds a fresh starter into a temporary directory (not build/starter), so the working tree is not
touched, then checks it with scripts/check_course_pack.py. The starter's own `make test` and
`make lint` run inside that temporary copy. Marking, DATA_CREDITS coverage and the no-trainer rule
are checked by the course-pack checker and are asserted again here on the built starter.
"""

# ruff: noqa: S603
from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LICENSE_MARK = "GNU AFFERO GENERAL PUBLIC LICENSE"


def _run(
    argv: list[str], cwd: Path = REPO_ROOT, timeout: int = 1800
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False
    )


def _tail(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit {result.returncode}\n" + (result.stdout + result.stderr)[-1500:]


@pytest.fixture(scope="module")
def starter(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A freshly built starter in a temporary directory, built once for this module."""
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")
    target = Path(tempfile.mkdtemp(prefix="gate9-starter-", dir=tmp_path_factory.getbasetemp()))
    result = _run(
        ["uv", "run", "python", "scripts/make_starter.py", "--target", str(target / "starter")]
    )
    assert result.returncode == 0, _tail(result)
    yield target / "starter"
    shutil.rmtree(target, ignore_errors=True)


def test_g910_course_pack_checker_passes(starter: Path) -> None:
    """G9.10: scripts/check_course_pack.py passes on the built starter.

    Marking sums to 100 with the 50-cap rule; DATA_CREDITS covers docs/DATASETS.md; the starter
    has no trainer, key, seed; AGPL LICENSE.
    """
    result = _run(
        ["uv", "run", "python", "scripts/check_course_pack.py", "--starter", str(starter)]
    )
    assert result.returncode == 0, _tail(result)


def test_g910_starter_has_no_trainer_key_or_seed(starter: Path) -> None:
    """G9.10: no trainer/ directory, no answer_key* file, no seed file; AGPL LICENSE present."""
    assert not (starter / "trainer").exists(), "starter contains trainer/"
    keys = [p.name for p in starter.rglob("answer_key*")]
    assert keys == [], f"starter contains answer-key files: {keys}"
    # "No seed" means the trainer's plant seeds (CT_PLANT_SEED*, kept in trainer/.env), not
    # provided code such as ct_actions/seed.py, which only seeds the dev authority table.
    seeds = [
        p.name
        for p in starter.rglob("*")
        if p.is_file() and (p.name == ".env" or "plant_seed" in p.name.lower())
    ]
    assert seeds == [], f"starter contains plant-seed files: {seeds}"
    license_path = starter / "LICENSE"
    assert license_path.is_file(), "starter has no LICENSE"
    assert LICENSE_MARK in license_path.read_text(encoding="utf-8", errors="replace")


def test_g910_starter_make_test_passes(starter: Path) -> None:
    """G9.10: the starter's provided tests pass (`make test`, no stack needed)."""
    if shutil.which("make") is None:
        pytest.skip("make is not on PATH")
    result = _run(["make", "test"], cwd=starter)
    assert result.returncode == 0, _tail(result)


def test_g910_starter_make_lint_passes(starter: Path) -> None:
    """G9.10: the starter's `make lint` passes (ruff, ruff format, mypy, ESLint for web/)."""
    if shutil.which("make") is None:
        pytest.skip("make is not on PATH")
    if shutil.which("corepack") is None:
        pytest.skip("corepack is not on PATH; the starter lint installs web/ with pnpm")
    result = _run(["make", "lint"], cwd=starter)
    assert result.returncode == 0, _tail(result)
