"""Settings of the action service, read from the environment (PHASE_5_PLAN A12).

Names are the ones in .env.example (PG_*, ERPNEXT_*, S3_*, ACTIONS_*). Nothing here reads the .env
file: the process environment is the source, as in the rest of the repo's runtime. Every secret is
`repr=False`, so a logged or printed Settings shows no key, secret or password. A bad value fails
with the variable's name only, never its value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field


class ConfigError(ValueError):
    """A setting is missing or malformed. The message names the variable, never its value."""


@dataclass(frozen=True)
class Settings:
    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_db: str = "controltower"
    pg_app_user: str = "ct_app"
    pg_app_password: str = field(default="", repr=False)
    pg_owner_user: str = "ct"
    pg_owner_password: str = field(default="", repr=False)
    erp_url: str = ""
    erp_key: str = field(default="", repr=False)
    erp_secret: str = field(default="", repr=False)
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_access_key: str = field(default="", repr=False)
    s3_secret_key: str = field(default="", repr=False)
    anchor_retention_days: int = 30
    actions_token: str = field(default="", repr=False)
    worker_poll_s: float = 5.0
    lease_s: int = 300

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build the settings from `environ` (the process environment when not given)."""
        env: Mapping[str, str] = os.environ if environ is None else environ
        return cls(
            pg_host=env.get("PG_HOST", "localhost"),
            pg_port=_int(env, "PG_PORT", 5432),
            pg_db=env.get("PG_DB", "controltower"),
            pg_app_user=env.get("PG_APP_USER", "ct_app"),
            pg_app_password=env.get("PG_APP_PASSWORD", ""),
            pg_owner_user=env.get("PG_USER", "ct"),
            pg_owner_password=env.get("PG_PASSWORD", ""),
            erp_url=env.get("ERPNEXT_URL", ""),
            erp_key=env.get("ERPNEXT_SERVICE_API_KEY", ""),
            erp_secret=env.get("ERPNEXT_SERVICE_API_SECRET", ""),
            s3_endpoint=env.get("S3_ENDPOINT", ""),
            s3_bucket=env.get("S3_BUCKET", ""),
            s3_access_key=env.get("S3_ACCESS_KEY", ""),
            s3_secret_key=env.get("S3_SECRET_KEY", ""),
            anchor_retention_days=_int(env, "ACTIONS_ANCHOR_RETENTION_DAYS", 30),
            actions_token=env.get("ACTIONS_TOKEN", ""),
            worker_poll_s=_float(env, "ACTIONS_WORKER_POLL_S", 5.0),
            lease_s=_int(env, "ACTIONS_LEASE_S", 300),
        )


def require_value(value: str, name: str) -> str:
    """Return `value`, or raise ConfigError naming `name` when it is empty."""
    if not value:
        raise ConfigError(f"{name} is not set: put it in the environment (see .env.example)")
    return value


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number") from exc


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc
