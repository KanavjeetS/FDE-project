"""Assistant settings from the environment (PHASE_7_PLAN section 5, D1, D3, D5).

Every secret is a `SecretStr` with `repr=False`, so no repr or log line can carry it. Defaults pin
the models of D1; the env keys override them and are stored on every run. Blank means unset.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import SecretStr

PROVIDERS: tuple[str, ...] = ("auto", "bedrock", "anthropic", "fake", "replay")
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_SMALL_MODEL = "claude-haiku-5-5"
DEFAULT_JUDGE_MODEL = "claude-sonnet-5-5"
DEFAULT_BUDGET_USD = Decimal("20")
REPO_ROOT = Path(__file__).resolve().parents[3]


class ConfigError(ValueError):
    """A setting is missing or malformed. The message names the key, never its value."""


def _value(env: Mapping[str, str], key: str, default: str | None = None) -> str | None:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _secret(env: Mapping[str, str], key: str) -> SecretStr | None:
    raw = _value(env, key)
    return None if raw is None else SecretStr(raw)


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = _value(env, key)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{key} must be an integer") from None


@dataclass(frozen=True)
class Settings:
    """The assistant's configuration. Build it with `from_env`."""

    provider: str
    model: str
    small_model: str
    judge_model: str
    eval_budget_usd: Decimal
    aws_region: str | None
    bedrock_profile: str | None
    anthropic_api_key: SecretStr | None = field(repr=False)
    pg_host: str
    pg_port: int
    pg_db: str
    pg_app_user: str
    pg_app_password: SecretStr | None = field(repr=False)
    rules_dir: Path

    def app_connect_kwargs(self) -> dict[str, Any]:
        """psycopg.connect arguments for the application login (ct_app, PG_APP_*), the same login
        the other packages use (ADR-15). The assistant's roles are reached with SET ROLE from it:
        ct_assistant for the tools, ct_assistant_log for the run store (migration 0015). No
        per-role password exists. Refuses, naming the key, when PG_APP_PASSWORD is blank."""
        if self.pg_app_password is None:
            raise ConfigError("PG_APP_PASSWORD is empty: run make env, then make db-migrate")
        return {
            "host": self.pg_host,
            "port": self.pg_port,
            "dbname": self.pg_db,
            "user": self.pg_app_user,
            "password": self.pg_app_password.get_secret_value(),
        }

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source: Mapping[str, str] = os.environ if env is None else env
        provider = (_value(source, "CT_ASSISTANT_PROVIDER", "auto") or "auto").lower()
        if provider not in PROVIDERS:
            raise ConfigError("CT_ASSISTANT_PROVIDER must be one of " + ", ".join(PROVIDERS))
        budget_raw = _value(source, "CT_EVAL_BUDGET_USD", str(DEFAULT_BUDGET_USD)) or ""
        try:
            budget = Decimal(budget_raw)
        except InvalidOperation:
            raise ConfigError("CT_EVAL_BUDGET_USD must be a decimal amount") from None
        if budget < 0:
            raise ConfigError("CT_EVAL_BUDGET_USD must not be negative")
        rules = _value(source, "CT_ASSISTANT_RULES_DIR")
        return cls(
            provider=provider,
            model=_value(source, "CT_ASSISTANT_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL,
            small_model=_value(source, "CT_ASSISTANT_SMALL_MODEL", DEFAULT_SMALL_MODEL)
            or DEFAULT_SMALL_MODEL,
            judge_model=_value(source, "CT_ASSISTANT_JUDGE_MODEL", DEFAULT_JUDGE_MODEL)
            or DEFAULT_JUDGE_MODEL,
            eval_budget_usd=budget,
            aws_region=_value(source, "AWS_REGION"),
            bedrock_profile=_value(source, "BEDROCK_INFERENCE_PROFILE"),
            anthropic_api_key=_secret(source, "ANTHROPIC_API_KEY"),
            pg_host=_value(source, "PG_HOST", "localhost") or "localhost",
            pg_port=_int(source, "PG_PORT", 5432),
            pg_db=_value(source, "PG_DB", "controltower") or "controltower",
            pg_app_user=_value(source, "PG_APP_USER", "ct_app") or "ct_app",
            pg_app_password=_secret(source, "PG_APP_PASSWORD"),
            rules_dir=Path(rules) if rules else REPO_ROOT / "logic" / "rules",
        )
