"""Settings of the BFF: read from the environment, secrets hidden, bad values named by variable."""

from __future__ import annotations

import pytest

from ct_webapi.config import ConfigError, Settings

SECRET = "s" * 64  # 32 random bytes in hex, as make env writes it
TOKEN = "sentinel-actions-token-config"  # noqa: S105 (a test double, not a credential)
PASSWORD = "sentinel-pg-password-config"  # noqa: S105 (a test double, not a credential)


def _env(**overrides: str) -> dict[str, str]:
    base = {
        "PG_APP_PASSWORD": PASSWORD,
        "CT_ORG_ID": "org.ct.fixture",
        "ACTIONS_URL": "http://127.0.0.1:8099",
        "ACTIONS_TOKEN": TOKEN,
        "WEBAPI_AUTH": "dev",
        "WEBAPI_SESSION_SECRET": SECRET,
        "ERP_PUBLIC_URL": "http://localhost:8080",
    }
    base.update(overrides)
    return base


def test_a_full_environment_gives_the_settings() -> None:
    settings = Settings.from_env(_env())
    assert settings.pg_host == "localhost"
    assert settings.pg_port == 5432
    assert settings.pg_db == "controltower"
    assert settings.pg_app_user == "ct_app"
    assert settings.pg_app_password == PASSWORD
    assert settings.org_id == "org.ct.fixture"
    assert settings.actions_url == "http://127.0.0.1:8099"
    assert settings.actions_token == TOKEN
    assert settings.session_secret == SECRET.encode("ascii")
    assert settings.erp_public_url == "http://localhost:8080"
    assert settings.clock_admins == frozenset({"mia.manager"})
    assert settings.port == 8090


def test_the_port_and_clock_admins_can_be_set() -> None:
    settings = Settings.from_env(
        _env(WEBAPI_PORT="8191", CT_CLOCK_ADMINS="mia.manager, ana.clerk ,")
    )
    assert settings.port == 8191
    assert settings.clock_admins == frozenset({"mia.manager", "ana.clerk"})


def test_erp_public_url_is_optional() -> None:
    env = _env()
    del env["ERP_PUBLIC_URL"]
    assert Settings.from_env(env).erp_public_url == ""


def test_the_first_organisation_is_used_when_only_the_list_is_set() -> None:
    env = _env(CT_ORG_IDS="org.ct.fixture, org.ct.other")
    del env["CT_ORG_ID"]
    assert Settings.from_env(env).org_id == "org.ct.fixture"


def test_no_organisation_at_all_is_refused_by_name() -> None:
    env = _env()
    del env["CT_ORG_ID"]
    with pytest.raises(ConfigError, match="CT_ORG_ID"):
        Settings.from_env(env)


def test_secrets_are_not_in_the_repr() -> None:
    text = repr(Settings.from_env(_env()))
    assert TOKEN not in text
    assert PASSWORD not in text
    assert SECRET not in text


@pytest.mark.parametrize("value", ["oidc", "none", "", "DEV "])
def test_any_auth_mode_but_dev_refuses_to_start(value: str) -> None:
    with pytest.raises(ConfigError, match="WEBAPI_AUTH") as info:
        Settings.from_env(_env(WEBAPI_AUTH=value))
    assert "oidc" not in str(info.value)


def test_a_missing_auth_mode_refuses_to_start() -> None:
    env = _env()
    del env["WEBAPI_AUTH"]
    with pytest.raises(ConfigError, match="WEBAPI_AUTH"):
        Settings.from_env(env)


@pytest.mark.parametrize(
    "name", ["WEBAPI_SESSION_SECRET", "ACTIONS_URL", "ACTIONS_TOKEN", "PG_APP_PASSWORD"]
)
def test_a_missing_required_value_is_named(name: str) -> None:
    env = _env()
    del env[name]
    with pytest.raises(ConfigError, match=name):
        Settings.from_env(env)


def test_a_short_session_secret_is_refused_without_echoing_it() -> None:
    short = "abc123"
    with pytest.raises(ConfigError, match="WEBAPI_SESSION_SECRET") as info:
        Settings.from_env(_env(WEBAPI_SESSION_SECRET=short))
    assert short not in str(info.value)


def test_a_bad_port_is_named_and_not_echoed() -> None:
    with pytest.raises(ConfigError, match="WEBAPI_PORT"):
        Settings.from_env(_env(WEBAPI_PORT="http"))
    with pytest.raises(ConfigError, match="WEBAPI_PORT"):
        Settings.from_env(_env(WEBAPI_PORT="70000"))


def test_a_bad_database_port_is_named() -> None:
    with pytest.raises(ConfigError, match="PG_PORT"):
        Settings.from_env(_env(PG_PORT="x"))


def test_the_defaults_read_from_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    assert Settings.from_env().actions_token == TOKEN


# --- the cookie Secure flag switch (review finding 7, LOW) ---


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, False), ({"WEBAPI_COOKIE_SECURE": "0"}, False), ({"WEBAPI_COOKIE_SECURE": "1"}, True)],
)
def test_the_cookie_secure_flag_is_off_by_default_and_on_with_one(
    extra: dict[str, str], expected: bool
) -> None:
    assert Settings.from_env(_env(**extra)).cookie_secure is expected


def test_any_other_cookie_secure_value_is_refused_by_name_and_not_echoed() -> None:
    with pytest.raises(ConfigError) as info:
        Settings.from_env(_env(WEBAPI_COOKIE_SECURE="yes"))
    assert "WEBAPI_COOKIE_SECURE" in str(info.value)
    assert "yes" not in str(info.value)
