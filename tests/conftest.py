"""Shared fixtures for the stack smoke tests (Phase 0, task 0.9).

Settings come from the repo's .env (names in .env.example); the process environment overrides it.
Nothing here prints secret values.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines. Comments (# ...) and blank lines are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def settings(repo_root: Path) -> Iterator[dict[str, str]]:
    """Merged settings: .env first, then the process environment."""
    merged = read_env_file(repo_root / ".env")
    merged.update(os.environ)
    yield merged
