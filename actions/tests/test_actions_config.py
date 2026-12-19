"""Settings from the environment (PHASE_5_PLAN A12): repo names, defaults, no secret in repr."""

from __future__ import annotations

import pytest

from ct_actions.config import ConfigError, Settings, require_value

SECRETS = (
    "pw-app-7731-zzq",
    "pw-owner-4410-kkx",
    "erp-key-93a-yyy",
    "erp-secret-22b-www",
    "s3-access-884-vvv",
    "s3-secret-665-uuu",
    "actions-token-108-ttt",
)


def full_env() -> dict[str, str]:
    return {
        "PG_HOST": "db.local",
        "PG_PORT": "5544",
        "PG_DB": "controltower",
        "PG_APP_USER": "ct_app",
        "PG_APP_PASSWORD": SECRETS[0],
        "PG_USER": "ct",
        "PG_PASSWORD": SECRETS[1],
        "ERPNEXT_URL": "http://erp.localhost:8080",
        "ERPNEXT_SERVICE_API_KEY": SECRETS[2],
        "ERPNEXT_SERVICE_API_SECRET": SECRETS[3],
        "S3_ENDPOINT": "http://seaweed.local:8333",
        "S3_BUCKET": "ct-anchors",
        "S3_ACCESS_KEY": SECRETS[4],
        "S3_SECRET_KEY": SECRETS[5],
        "ACTIONS_TOKEN": SECRETS[6],
        "ACTIONS_ANCHOR_RETENTION_DAYS": "7",
        "ACTIONS_WORKER_POLL_S": "2.5",
        "ACTIONS_LEASE_S": "120",
    }


def test_defaults_when_nothing_is_set() -> None:
    settings = Settings.from_env({})
    assert settings.pg_host == "localhost"
    assert settings.pg_port == 5432
    assert settings.pg_db == "controltower"
    assert settings.pg_app_user == "ct_app"
    assert settings.pg_owner_user == "ct"
    assert settings.anchor_retention_days == 30
    assert settings.worker_poll_s == 5.0
    assert settings.lease_s == 300
    assert settings.pg_app_password == ""


def test_the_repo_env_names_are_read() -> None:
    settings = Settings.from_env(full_env())
    assert settings.pg_host == "db.local"
    assert settings.pg_port == 5544
    assert settings.pg_app_password == SECRETS[0]
    assert settings.pg_owner_password == SECRETS[1]
    assert settings.erp_url == "http://erp.localhost:8080"
    assert settings.erp_key == SECRETS[2]
    assert settings.erp_secret == SECRETS[3]
    assert settings.s3_endpoint == "http://seaweed.local:8333"
    assert settings.s3_bucket == "ct-anchors"
    assert settings.s3_access_key == SECRETS[4]
    assert settings.s3_secret_key == SECRETS[5]
    assert settings.actions_token == SECRETS[6]
    assert settings.anchor_retention_days == 7
    assert settings.worker_poll_s == 2.5
    assert settings.lease_s == 120


def test_repr_never_shows_a_secret_but_shows_plain_settings() -> None:
    text = repr(Settings.from_env(full_env()))
    for secret in SECRETS:
        assert secret not in text
    assert "ct-anchors" in text
    assert "db.local" in text


def test_a_bad_integer_names_the_variable_and_not_the_value() -> None:
    with pytest.raises(ConfigError, match="PG_PORT") as info:
        Settings.from_env({"PG_PORT": "not-a-port-marker"})
    assert "not-a-port-marker" not in str(info.value)


def test_require_value_names_the_missing_variable() -> None:
    assert require_value("x", "PG_APP_PASSWORD") == "x"
    with pytest.raises(ConfigError, match="PG_APP_PASSWORD"):
        require_value("", "PG_APP_PASSWORD")
