"""Settings from the environment: defaults, validation, and secrets never shown in repr."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from ct_assistant.config import (
    DEFAULT_MODEL,
    DEFAULT_SMALL_MODEL,
    REPO_ROOT,
    ConfigError,
    Settings,
)


def test_defaults_pin_the_planned_models_and_budget() -> None:
    settings = Settings.from_env({})
    assert settings.provider == "auto"
    assert settings.model == DEFAULT_MODEL == "claude-sonnet-5-5"
    assert settings.small_model == DEFAULT_SMALL_MODEL == "claude-haiku-5-5"
    assert settings.judge_model == "claude-sonnet-5-5"
    assert settings.eval_budget_usd == Decimal("20")
    assert settings.anthropic_api_key is None
    assert settings.pg_app_user == "ct_app"
    assert settings.pg_app_password is None
    assert settings.rules_dir == REPO_ROOT / "logic" / "rules"


def test_env_values_override_the_defaults() -> None:
    settings = Settings.from_env(
        {
            "CT_ASSISTANT_PROVIDER": "Anthropic",
            "CT_ASSISTANT_MODEL": "claude-sonnet-5-5",
            "CT_ASSISTANT_SMALL_MODEL": "  ",
            "CT_EVAL_BUDGET_USD": "7.5",
            "AWS_REGION": "ap-south-1",
            "BEDROCK_INFERENCE_PROFILE": "ap.profile",
            "PG_PORT": "6543",
            "CT_ASSISTANT_RULES_DIR": "custom/rules",
        }
    )
    assert settings.provider == "anthropic"
    assert settings.small_model == DEFAULT_SMALL_MODEL  # blank means unset
    assert settings.eval_budget_usd == Decimal("7.5")
    assert settings.aws_region == "ap-south-1"
    assert settings.bedrock_profile == "ap.profile"
    assert settings.pg_port == 6543
    assert settings.rules_dir == Path("custom/rules")


def test_secrets_never_appear_in_repr() -> None:
    settings = Settings.from_env(
        {
            "ANTHROPIC_API_KEY": "test-key-not-real",
            "PG_APP_PASSWORD": "test-pg-not-real",
        }
    )
    text = repr(settings)
    assert "test-key-not-real" not in text
    assert "test-pg-not-real" not in text
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "test-key-not-real"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"CT_ASSISTANT_PROVIDER": "openai"}, "CT_ASSISTANT_PROVIDER"),
        ({"CT_EVAL_BUDGET_USD": "lots"}, "CT_EVAL_BUDGET_USD"),
        ({"CT_EVAL_BUDGET_USD": "-1"}, "CT_EVAL_BUDGET_USD"),
        ({"PG_PORT": "http"}, "PG_PORT"),
    ],
)
def test_bad_values_are_refused_with_the_key_name(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)


def test_the_process_environment_is_read_when_no_mapping_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CT_ASSISTANT_MODEL", "claude-haiku-5-5")
    assert Settings.from_env().model == "claude-haiku-5-5"


def test_the_application_login_is_ct_app_from_pg_app_keys_only() -> None:
    env = {"PG_APP_PASSWORD": "pg-app-not-real", "PG_PORT": "6543"}
    kwargs = Settings.from_env(env).app_connect_kwargs()
    assert kwargs == {
        "host": "localhost",
        "port": 6543,
        "dbname": "controltower",
        "user": "ct_app",
        "password": "pg-app-not-real",
    }


def test_a_blank_application_password_is_refused_naming_the_key() -> None:
    with pytest.raises(ConfigError, match="PG_APP_PASSWORD"):
        Settings.from_env({"PG_APP_PASSWORD": "  "}).app_connect_kwargs()
