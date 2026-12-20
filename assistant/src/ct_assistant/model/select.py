"""Provider selection and the day-one probe (PHASE_7_PLAN D3, section 6).

Order for `auto`: Bedrock when AWS_REGION, BEDROCK_INFERENCE_PROFILE and a local AWS credential
are present and a 1-token probe succeeds; otherwise the Claude API when ANTHROPIC_API_KEY is set.
With no credential, nothing is sent: `NoCredentialError` is raised before any client call.
The probe sends one token of `ping` only when a credential exists, and reports only the error
class (never the message, which may echo data).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ct_assistant.config import ConfigError, Settings
from ct_assistant.model.anthropic_api import AnthropicClient
from ct_assistant.model.base import ModelClient, ModelError, ModelRequest
from ct_assistant.model.bedrock import BedrockClient
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.replay import ReplayClient


class NoCredentialError(ConfigError):
    """No usable model credential is configured. Nothing was sent."""


class ProbeFailedError(ModelError):
    """An explicitly chosen provider failed its probe. The error class is in the message."""


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    error_type: str | None


@dataclass(frozen=True)
class Decision:
    provider: str
    model: str
    reason: str
    probe: ProbeResult | None

    def log_fields(self) -> dict[str, str | bool | None]:
        return {
            "provider": self.provider,
            "model": self.model,
            "reason": self.reason,
            "probe_ok": None if self.probe is None else self.probe.ok,
            "probe_error": None if self.probe is None else self.probe.error_type,
        }


def has_aws_credentials(env: Mapping[str, str] | None = None, home: Path | None = None) -> bool:
    """Local check only (no network): true if an AWS key, profile or credentials file is set."""
    source: Mapping[str, str] = os.environ if env is None else env
    if source.get("AWS_ACCESS_KEY_ID") or source.get("AWS_PROFILE"):
        return True
    base = Path.home() if home is None else home
    return (base / ".aws" / "credentials").is_file()


def probe(client: ModelClient) -> ProbeResult:
    """One token of `ping`. Any failure is reported as its error class, never raised."""
    request = ModelRequest(
        system="",
        messages=[{"role": "user", "content": "ping"}],
        max_tokens=1,
        effort="low",
    )
    try:
        client.create(request)
    except Exception as exc:
        return ProbeResult(ok=False, error_type=type(exc).__name__)
    return ProbeResult(ok=True, error_type=None)


def select_client(
    settings: Settings,
    *,
    probe_enabled: bool = True,
    replay_path: Path | None = None,
    aws_credentials_present: bool | None = None,
    sdk_bedrock: Any | None = None,
    sdk_anthropic: Any | None = None,
) -> tuple[ModelClient, Decision]:
    """The client the run will use, and why. See the module docstring for the order."""
    provider = settings.provider
    if provider == "fake":
        return FakeClient(model=settings.model), Decision("fake", settings.model, "explicit", None)
    if provider == "replay":
        if replay_path is None:
            raise ConfigError("provider replay needs a recording path")
        replay = ReplayClient.from_file(replay_path, settings.model)
        return replay, Decision("replay", settings.model, "explicit", None)

    creds = has_aws_credentials() if aws_credentials_present is None else aws_credentials_present
    bedrock_ready = bool(settings.aws_region and settings.bedrock_profile and creds)
    if provider == "bedrock":
        if not bedrock_ready:
            raise NoCredentialError(
                "provider bedrock needs AWS_REGION, BEDROCK_INFERENCE_PROFILE and AWS credentials"
            )
        return _bedrock(settings, probe_enabled, sdk_bedrock, reason="explicit")
    if provider == "anthropic":
        if settings.anthropic_api_key is None:
            raise NoCredentialError("provider anthropic needs ANTHROPIC_API_KEY")
        return _claude_api(settings, probe_enabled, sdk_anthropic, reason="explicit")

    fallback_reason = ""
    if bedrock_ready:
        try:
            return _bedrock(settings, probe_enabled, sdk_bedrock, reason="auto: bedrock")
        except ProbeFailedError as exc:
            fallback_reason = f"{exc}; "
    if settings.anthropic_api_key is not None:
        return _claude_api(
            settings, probe_enabled, sdk_anthropic, reason=fallback_reason + "auto: claude api"
        )
    raise NoCredentialError(
        "no model credential: set ANTHROPIC_API_KEY, or AWS_REGION, BEDROCK_INFERENCE_PROFILE "
        "and AWS credentials"
    )


def _bedrock(
    settings: Settings,
    probe_enabled: bool,
    sdk: Any | None,
    *,
    reason: str,
) -> tuple[ModelClient, Decision]:
    assert settings.aws_region is not None and settings.bedrock_profile is not None  # noqa: S101
    client = BedrockClient(settings.bedrock_profile, settings.aws_region, sdk=sdk)
    result = probe(client) if probe_enabled else None
    if result is not None and not result.ok:
        raise ProbeFailedError(f"bedrock probe failed: {result.error_type}")
    return client, Decision("bedrock", settings.bedrock_profile, reason, result)


def _claude_api(
    settings: Settings,
    probe_enabled: bool,
    sdk: Any | None,
    *,
    reason: str,
) -> tuple[ModelClient, Decision]:
    assert settings.anthropic_api_key is not None  # noqa: S101
    client = AnthropicClient(settings.model, settings.anthropic_api_key, sdk=sdk)
    result = probe(client) if probe_enabled else None
    if result is not None and not result.ok:
        raise ProbeFailedError(f"claude api probe failed: {result.error_type}")
    return client, Decision("anthropic", settings.model, reason, result)
