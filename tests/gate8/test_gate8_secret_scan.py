"""G8.6 support: the secret scan covers every secret-bearing setting, not only the test passwords.

Offline. The scan's selection rule is checked on setting names and on in-memory values; no secret
is printed. The live audit and bench-report tests use the same helpers
(tests/gate8/test_gate8_audit.py).
"""

from __future__ import annotations

from gate8.support import MIN_SECRET_LENGTH, leaked_names, secret_names, secret_values

SECRET_SETTINGS = (
    "PG_PASSWORD",
    "PG_APP_PASSWORD",
    "POSTGRES_PASSWORD",
    "KEYCLOAK_ADMIN_PASSWORD",
    "OF_OIDC_CLIENT_SECRET",
    "CT_BRIDGE_CLIENT_SECRET",
    "CT_PW_BUYER",
    "CT_ASSISTANT_PG_PASSWORD",
    "ANTHROPIC_API_KEY",
    "ERPNEXT_SERVICE_API_SECRET",
    "ERPNEXT_LEARNER1_API_KEY",
    "S3_SECRET_KEY",
    "SHAREPOINT_CLIENT_SECRET",
    "ACTIONS_TOKEN",
    "WEBAPI_SESSION_SECRET",
    "LOCAL_SECRET_KEYS",
)
PLAIN_SETTINGS = ("PG_HOST", "PG_PORT", "KL_MCP_PORT", "KL_LLM", "AWS_REGION", "ERPNEXT_URL")


def test_the_scan_selects_database_keycloak_llm_erp_and_storage_secrets() -> None:
    selected = secret_names(SECRET_SETTINGS)

    assert set(selected) == set(SECRET_SETTINGS)


def test_plain_settings_are_not_selected() -> None:
    assert secret_names(PLAIN_SETTINGS) == ()


def test_empty_and_short_values_are_skipped_and_the_rest_are_kept() -> None:
    long_value = "x" * MIN_SECRET_LENGTH
    values = {
        "PG_PASSWORD": "",
        "CT_PW_BUYER": "a" * (MIN_SECRET_LENGTH - 1),
        "ANTHROPIC_API_KEY": long_value,
        "PG_HOST": "localhost",
    }

    assert secret_values(values) == {"ANTHROPIC_API_KEY": long_value}


def test_a_planted_database_password_in_text_is_reported_by_its_setting_name() -> None:
    values = {"PG_PASSWORD": "pw-planted-7731", "PG_HOST": "localhost"}
    text = "row detail: connect user=ct password=pw-planted-7731 host=localhost"

    assert leaked_names(text, values) == ["PG_PASSWORD"]


def test_clean_text_reports_no_leak() -> None:
    values = {"PG_PASSWORD": "pw-planted-7731", "ANTHROPIC_API_KEY": "sk-ant-planted-99887766"}

    assert leaked_names("no secret here", values) == []
