"""Provider selection and the probe (PHASE_7_PLAN D3, section 6 stop rules), offline."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from ct_assistant.config import ConfigError, Settings
from ct_assistant.model.base import ModelError, ModelRequest, Usage, make_response
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.select import (
    NoCredentialError,
    ProbeFailedError,
    ProbeResult,
    has_aws_credentials,
    probe,
    select_client,
)


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "provider": "auto",
        "model": "claude-sonnet-5-5",
        "small_model": "claude-haiku-5-5",
        "judge_model": "claude-sonnet-5-5",
        "eval_budget_usd": Decimal("20"),
        "aws_region": None,
        "bedrock_profile": None,
        "anthropic_api_key": None,
        "pg_host": "localhost",
        "pg_port": 5432,
        "pg_db": "controltower",
        "pg_app_user": "ct_app",
        "pg_app_password": None,
        "rules_dir": Path("/nonexistent"),
    }
    base.update(overrides)
    return Settings(**base)


class _Messages:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.calls = 0

    def create(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return SimpleNamespace(
            model=kwargs["model"],
            stop_reason="max_tokens",
            content=[SimpleNamespace(type="text", text="p")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_details=None,
        )


class _Sdk:
    def __init__(self, fail: Exception | None = None) -> None:
        self.messages = _Messages(fail)


def test_no_credential_means_no_call_at_all() -> None:
    sdk = _Sdk()
    with pytest.raises(NoCredentialError):
        select_client(_settings(), aws_credentials_present=False, sdk_anthropic=sdk)
    assert sdk.messages.calls == 0


def test_auto_prefers_bedrock_when_its_probe_succeeds() -> None:
    bedrock = _Sdk()
    anthropic_sdk = _Sdk()
    settings = _settings(
        aws_region="ap-south-1",
        bedrock_profile="ap.profile",
        anthropic_api_key=SecretStr("test-key-not-real"),
    )
    client, decision = select_client(
        settings,
        aws_credentials_present=True,
        sdk_bedrock=bedrock,
        sdk_anthropic=anthropic_sdk,
    )
    assert client.provider == "bedrock"
    assert decision.provider == "bedrock"
    assert decision.probe is not None and decision.probe.ok is True
    assert bedrock.messages.calls == 1
    assert anthropic_sdk.messages.calls == 0


def test_auto_falls_back_to_the_claude_api_when_the_bedrock_probe_fails() -> None:
    bedrock = _Sdk(fail=RuntimeError("denied"))
    settings = _settings(
        aws_region="ap-south-1",
        bedrock_profile="ap.profile",
        anthropic_api_key=SecretStr("test-key-not-real"),
    )
    client, decision = select_client(
        settings,
        aws_credentials_present=True,
        sdk_bedrock=bedrock,
        sdk_anthropic=_Sdk(),
    )
    assert client.provider == "anthropic"
    assert decision.probe is not None and decision.probe.ok is True
    assert "bedrock probe failed" in decision.reason
    assert "RuntimeError" in decision.reason
    assert "denied" not in decision.reason


def test_probe_disabled_skips_the_network_check() -> None:
    bedrock = _Sdk()
    settings = _settings(aws_region="ap-south-1", bedrock_profile="ap.profile")
    client, decision = select_client(
        settings, aws_credentials_present=True, sdk_bedrock=bedrock, probe_enabled=False
    )
    assert client.provider == "bedrock"
    assert decision.probe is None
    assert bedrock.messages.calls == 0


def test_explicit_bedrock_with_a_failing_probe_is_an_error_not_a_fallback() -> None:
    settings = _settings(provider="bedrock", aws_region="ap-south-1", bedrock_profile="ap.profile")
    with pytest.raises(ProbeFailedError, match="RuntimeError"):
        select_client(
            settings,
            aws_credentials_present=True,
            sdk_bedrock=_Sdk(fail=RuntimeError("x")),
        )


def test_explicit_bedrock_without_aws_region_or_credentials_is_refused() -> None:
    with pytest.raises(NoCredentialError):
        select_client(_settings(provider="bedrock"), aws_credentials_present=True)
    settings = _settings(provider="bedrock", aws_region="r", bedrock_profile="p")
    with pytest.raises(NoCredentialError):
        select_client(settings, aws_credentials_present=False)


def test_explicit_anthropic_needs_a_key() -> None:
    with pytest.raises(NoCredentialError):
        select_client(_settings(provider="anthropic"), probe_enabled=False)
    client, decision = select_client(
        _settings(provider="anthropic", anthropic_api_key=SecretStr("test-key-not-real")),
        probe_enabled=False,
        sdk_anthropic=_Sdk(),
    )
    assert client.provider == "anthropic"
    assert decision.reason == "explicit"


def test_explicit_fake_is_allowed_for_tests() -> None:
    client, decision = select_client(_settings(provider="fake"))
    assert isinstance(client, FakeClient)
    assert decision.provider == "fake"


def test_explicit_replay_needs_a_recording(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        select_client(_settings(provider="replay"))
    with pytest.raises(ModelError):
        select_client(_settings(provider="replay"), replay_path=tmp_path / "missing.json")


def test_probe_reports_the_error_type_only() -> None:
    class Boom:
        provider = "x"
        model = "m"

        def create(self, request: ModelRequest) -> Any:
            raise ValueError("message that must not be logged")

    result = probe(Boom())
    assert result == ProbeResult(ok=False, error_type="ValueError")


def test_probe_sends_one_token_and_reports_success() -> None:
    seen: list[ModelRequest] = []

    class Ok:
        provider = "fake"
        model = "m"

        def create(self, request: ModelRequest) -> Any:
            seen.append(request)
            return make_response(model="m", text="p", usage=Usage(1, 1), stop_reason="max_tokens")

    assert probe(Ok()) == ProbeResult(ok=True, error_type=None)
    assert seen[0].max_tokens == 1
    assert seen[0].tools == []


def test_aws_credentials_are_detected_locally(tmp_path: Path) -> None:
    assert has_aws_credentials(env={}, home=tmp_path) is False
    assert has_aws_credentials(env={"AWS_PROFILE": "controltower"}, home=tmp_path) is True
    assert has_aws_credentials(env={"AWS_ACCESS_KEY_ID": "x"}, home=tmp_path) is True
    (tmp_path / ".aws").mkdir()
    (tmp_path / ".aws" / "credentials").write_text("[default]\n", encoding="utf-8")
    assert has_aws_credentials(env={}, home=tmp_path) is True


def test_a_decision_logs_no_secret() -> None:
    settings = _settings(provider="fake")
    _, decision = select_client(settings)
    fields = decision.log_fields()
    assert fields["provider"] == "fake"
    assert "key" not in " ".join(str(v) for v in fields.values()).lower()
