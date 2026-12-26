"""Settings of the BFF, read from the environment (PHASE_6_PLAN W6, section 4).

Names are those of .env.example. Nothing here reads the .env file: the process environment is the
source, as in the rest of the repo. Every secret is `repr=False`, so a printed Settings shows none.
A bad or missing value fails with the variable's name only, never its value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

DEFAULT_PORT: Final = 8090
MIN_SECRET_LENGTH: Final = 32
AUTH_MODE: Final = "dev"


class ConfigError(ValueError):
    """A setting is missing or malformed. The message names the variable, never its value."""


@dataclass(frozen=True)
class Settings:
    pg_host: str
    pg_port: int
    pg_db: str
    pg_app_user: str
    pg_app_password: str = field(repr=False)
    org_id: str
    actions_url: str
    actions_token: str = field(repr=False)
    session_secret: bytes = field(repr=False)
    erp_public_url: str
    clock_admins: frozenset[str]
    port: int = DEFAULT_PORT
    # the Secure attribute of the session cookie: off for local http, on behind https
    cookie_secure: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build the settings from `environ` (the process environment when not given)."""
        env: Mapping[str, str] = os.environ if environ is None else environ
        if env.get("WEBAPI_DEPLOYMENT", "local").strip().lower() != "local":
            raise ConfigError(
                "WEBAPI_DEPLOYMENT must be local: public/staging sign-in is unsupported"
            )
        auth = _text(env, "WEBAPI_AUTH")
        if auth != AUTH_MODE:
            raise ConfigError("WEBAPI_AUTH must be 'dev' in this phase (Keycloak is deferred)")
        secret = _text(env, "WEBAPI_SESSION_SECRET")
        if len(secret) < MIN_SECRET_LENGTH:
            raise ConfigError(
                f"WEBAPI_SESSION_SECRET must be at least {MIN_SECRET_LENGTH} characters"
            )
        return cls(
            pg_host=env.get("PG_HOST", "localhost"),
            pg_port=_int(env, "PG_PORT", 5432, 1, 65535),
            pg_db=env.get("PG_DB", "controltower"),
            pg_app_user=env.get("PG_APP_USER", "ct_app"),
            pg_app_password=_text(env, "PG_APP_PASSWORD"),
            org_id=_org(env),
            actions_url=_text(env, "ACTIONS_URL").rstrip("/"),
            actions_token=_text(env, "ACTIONS_TOKEN"),
            session_secret=secret.encode("utf-8"),
            erp_public_url=env.get("ERP_PUBLIC_URL", "").rstrip("/"),
            clock_admins=_names(env.get("CT_CLOCK_ADMINS", "mia.manager")),
            port=_int(env, "WEBAPI_PORT", DEFAULT_PORT, 1, 65535),
            cookie_secure=_flag(env, "WEBAPI_COOKIE_SECURE"),
        )


def _text(env: Mapping[str, str], name: str) -> str:
    """A required, non-blank value, or ConfigError naming `name`."""
    value = env.get(name, "")
    if not value.strip():
        raise ConfigError(f"{name} is not set: put it in the environment (see .env.example)")
    return value


def _org(env: Mapping[str, str]) -> str:
    """CT_ORG_ID, or the first of CT_ORG_IDS (the organisation the actions are written for)."""
    single = env.get("CT_ORG_ID", "").strip()
    if single:
        return single
    first = [part.strip() for part in env.get("CT_ORG_IDS", "").split(",") if part.strip()]
    if not first:
        raise ConfigError("CT_ORG_ID is not set: put it in the environment (see .env.example)")
    return first[0]


def _flag(env: Mapping[str, str], name: str) -> bool:
    """A 0/1 switch: unset or 0 is off, 1 is on, anything else is refused by name."""
    raw = env.get(name, "")
    if raw in ("", "0"):
        return False
    if raw == "1":
        return True
    raise ConfigError(f"{name} must be 0 or 1")


def _names(raw: str) -> frozenset[str]:
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _int(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name, "")
    if raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name} is out of range")
    return value
