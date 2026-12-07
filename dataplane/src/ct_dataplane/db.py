"""Settings and the Postgres connection for the data-plane commands (Phase 1, tasks 1.7 and 1.8).

Settings come from the repo's .env (names in .env.example), then from the process environment,
which wins. No setting value is printed, so a password never reaches a terminal or a log.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[3]


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines. Blank lines and comments are skipped; a trailing " # ..." is dropped."""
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


def settings(root: Path = REPO_ROOT) -> dict[str, str]:
    """The .env values, overridden by anything set in the process environment."""
    merged = read_env_file(root / ".env")
    merged.update(os.environ)
    return merged


def connect(values: Mapping[str, str]) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host=values.get("PG_HOST", "localhost"),
        port=int(values.get("PG_PORT", "5432")),
        dbname=values.get("PG_DB", "controltower"),
        user=values.get("PG_USER", "ct"),
        password=values.get("PG_PASSWORD", ""),
    )
