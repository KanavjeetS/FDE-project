"""Fake, replay, recording, Claude API and Bedrock clients, offline (PHASE_7_PLAN D3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ct_assistant.model.anthropic_api import AnthropicClient
from ct_assistant.model.base import ModelError, ModelRequest, Usage, make_response, request_sha256
from ct_assistant.model.bedrock import BedrockClient
from ct_assistant.model.fake import FakeClient
from ct_assistant.model.replay import (
    REPLAY_FORMAT,
    RecordingClient,
    ReplayClient,
    ReplayMiss,
)


def _request(text: str = "hello") -> ModelRequest:
    return ModelRequest(
        system="s", messages=[{"role": "user", "content": text}], max_tokens=64, effort="low"
    )


def test_fake_client_returns_the_script_in_order_and_records_requests() -> None:
    first = make_response(model="fake", text="one", usage=Usage(input_tokens=1))
    client = FakeClient(script=[first])
    assert client.provider == "fake"
    assert client.create(_request("a")) == first
    assert client.requests[0].messages[0]["content"] == "a"


def test_fake_client_raises_when_the_script_runs_out_or_holds_an_error() -> None:
    client = FakeClient(script=[ModelError("boom")])
    with pytest.raises(ModelError, match="boom"):
        client.create(_request())
    with pytest.raises(ModelError, match="exhausted"):
        client.create(_request())


def test_replay_answers_from_the_recording_by_request_hash(tmp_path: Path) -> None:
    response = make_response(model="claude-haiku-5-5", text='{"ok": true}', usage=Usage(3, 4))
    request = _request("recorded")
    key = request_sha256("claude-haiku-5-5", request)
    path = tmp_path / "rec.json"
    path.write_text(
        json.dumps(
            {
                "format": REPLAY_FORMAT,
                "model": "claude-haiku-5-5",
                "entries": {key: response.to_dict()},
            }
        ),
        encoding="utf-8",
    )
    client = ReplayClient.from_file(path, "claude-haiku-5-5")
    assert client.provider == "replay"
    assert client.create(request).text == '{"ok": true}'
    with pytest.raises(ReplayMiss):
        client.create(_request("never recorded"))


def test_replay_refuses_a_file_of_another_format_or_model(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": "other", "model": "m", "entries": {}}), encoding="utf-8")
    with pytest.raises(ModelError, match="format"):
        ReplayClient.from_file(bad, "m")
    good = tmp_path / "good.json"
    good.write_text(
        json.dumps({"format": REPLAY_FORMAT, "model": "m", "entries": {}}), encoding="utf-8"
    )
    with pytest.raises(ModelError, match="model"):
        ReplayClient.from_file(good, "other-model")


def test_recording_client_writes_responses_only_and_replays_them(tmp_path: Path) -> None:
    inner = FakeClient(
        model="claude-haiku-5-5",
        script=[make_response(model="claude-haiku-5-5", text="x", usage=Usage(1, 1))],
    )
    recorder = RecordingClient(inner)
    assert recorder.provider == "fake"
    recorder.create(_request("q"))
    out = tmp_path / "run.json"
    recorder.write(out, model="claude-haiku-5-5")
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["format"] == REPLAY_FORMAT
    raw = out.read_text(encoding="utf-8").lower()
    assert "authorization" not in raw and "x-api-key" not in raw
    replay = ReplayClient.from_file(out, "claude-haiku-5-5")
    assert replay.create(_request("q")).text == "x"


class _Messages:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] | None = None

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        from types import SimpleNamespace

        return SimpleNamespace(
            model="claude-sonnet-5-5",
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text="done")],
            usage=SimpleNamespace(input_tokens=9, output_tokens=2),
            stop_details=None,
        )


class _Sdk:
    def __init__(self) -> None:
        self.messages = _Messages()


def test_anthropic_client_sends_no_temperature_and_returns_the_text() -> None:
    sdk = _Sdk()
    client = AnthropicClient("claude-sonnet-5-5", "unused-key", sdk=sdk)
    assert client.provider == "anthropic"
    resp = client.create(_request())
    assert resp.text == "done"
    assert sdk.messages.kwargs is not None
    assert "temperature" not in sdk.messages.kwargs
    assert sdk.messages.kwargs["output_config"] == {"effort": "low"}


def test_anthropic_client_builds_its_own_sdk_from_a_secret() -> None:
    from pydantic import SecretStr

    client = AnthropicClient("claude-haiku-5-5", SecretStr("test-key-not-real"))
    assert client.provider == "anthropic"
    assert client.model == "claude-haiku-5-5"
    assert "test-key-not-real" not in repr(client.__dict__.get("model"))


def test_bedrock_client_uses_the_given_profile_and_the_same_surface() -> None:
    """The Bedrock client sends the profile id as the model and nothing forbidden."""
    sdk = _Sdk()
    client = BedrockClient("profile-id-from-env", "ap-south-1", sdk=sdk)
    assert client.provider == "bedrock"
    assert client.model == "profile-id-from-env"
    client.create(_request())
    assert sdk.messages.kwargs is not None
    assert sdk.messages.kwargs["model"] == "profile-id-from-env"
    assert "tool_choice" not in sdk.messages.kwargs
