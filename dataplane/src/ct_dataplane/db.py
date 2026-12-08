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
    """The database owner's login (PG_USER): migrations and operator tools such as dq-report only.

    The owner is a superuser and bypasses row-level security, so the application never uses it.
    """
    return psycopg.connect(
        host=values.get("PG_HOST", "localhost"),
        port=int(values.get("PG_PORT", "5432")),
        dbname=values.get("PG_DB", "controltower"),
        user=values.get("PG_USER", "ct"),
        password=values.get("PG_PASSWORD", ""),
    )


class MissingAppLoginError(RuntimeError):
    """The application login cannot be used: no password in .env, or the login was refused."""


def app_password(values: Mapping[str, str]) -> str:
    """PG_APP_PASSWORD, or MissingAppLoginError naming the fix. Call it early to fail fast."""
    password = values.get("PG_APP_PASSWORD", "")
    if not password:
        raise MissingAppLoginError(
            "PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`"
        )
    return password


def connect_app(values: Mapping[str, str]) -> psycopg.Connection[tuple[object, ...]]:
    """The application's login, ct_app (migration 0005, ADR-15): not a superuser, ingest rights
    only. Raises MissingAppLoginError, naming the fix, when its password is not in .env or the
    login is refused (most often because `make db-migrate` has not run since the last pull)."""
    password = app_password(values)
    user = values.get("PG_APP_USER", "ct_app")
    try:
        return psycopg.connect(
            host=values.get("PG_HOST", "localhost"),
            port=int(values.get("PG_PORT", "5432")),
            dbname=values.get("PG_DB", "controltower"),
            user=user,
            password=password,
        )
    except psycopg.OperationalError as exc:
        raise MissingAppLoginError(
            f"could not log in as {user} ({type(exc).__name__}: {exc}). If the database is up, "
            "run `make db-migrate`: it creates the role and sets its password from .env"
        ) from exc
