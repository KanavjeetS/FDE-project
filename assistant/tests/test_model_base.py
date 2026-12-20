"""Model layer base: request shape, strict tools, hashing, response parsing (PHASE_7_PLAN D1-D3)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from ct_assistant.model.base import (
    ModelCallError,
    ModelRequest,
    ModelResponse,
    ToolUse,
    Usage,
    build_messages_kwargs,
    call_sdk,
    make_response,
    request_sha256,
    response_from_sdk,
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"diagnosis": {"type": "string"}},
    "required": ["diagnosis"],
    "additionalProperties": False,
}
TOOL: dict[str, Any] = {
    "name": "get_po",
    "description": "Read a purchase order.",
    "input_schema": {
        "type": "object",
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
        "additionalProperties": False,
    },
}


def _request(**overrides: Any) -> ModelRequest:
    data: dict[str, Any] = {
        "system": "You are a test.",
        "messages": [{"role": "user", "content": "hello"}],
        "max_tokens": 512,
        "effort": "low",
        "tools": [TOOL],
        "output_schema": SCHEMA,
    }
    data.update(overrides)
    return ModelRequest(**data)


def test_kwargs_never_carry_sampling_or_forced_tool_choice() -> None:
    kwargs = build_messages_kwargs("claude-sonnet-5-5", _request())
    assert "temperature" not in kwargs
    assert "top_p" not in kwargs
    assert "tool_choice" not in kwargs
    assert "thinking" not in kwargs
    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }


def test_tools_are_strict_and_closed() -> None:
    kwargs = build_messages_kwargs("claude-haiku-5-5", _request())
    (tool,) = kwargs["tools"]
    assert tool["strict"] is True
    assert tool["input_schema"]["additionalProperties"] is False
    assert tool["name"] == "get_po"


def test_an_open_tool_schema_is_refused() -> None:
    open_tool = {**TOOL, "input_schema": {"type": "object", "properties": {}}}
    with pytest.raises(ValueError, match="additionalProperties"):
        build_messages_kwargs("claude-haiku-5-5", _request(tools=[open_tool]))


def test_no_tools_and_no_schema_omit_those_keys() -> None:
    kwargs = build_messages_kwargs(
        "claude-haiku-5-5", _request(tools=[], output_schema=None, system="")
    )
    assert "tools" not in kwargs
    assert "system" not in kwargs
    assert kwargs["output_config"] == {"effort": "low"}


@pytest.mark.parametrize(("max_tokens", "effort"), [(0, "low"), (10, "extreme")])
def test_bad_budget_or_effort_is_refused(max_tokens: int, effort: str) -> None:
    with pytest.raises(ValueError):
        build_messages_kwargs("claude-haiku-5-5", _request(max_tokens=max_tokens, effort=effort))


def test_request_hash_is_stable_and_model_sensitive() -> None:
    a = request_sha256("claude-sonnet-5-5", _request())
    assert a == request_sha256("claude-sonnet-5-5", _request())
    assert len(a) == 64
    assert a != request_sha256("claude-haiku-5-5", _request())
    assert a != request_sha256("claude-sonnet-5-5", _request(max_tokens=513))


def _block(**fields: Any) -> SimpleNamespace:
    return SimpleNamespace(**fields)


def test_response_from_sdk_splits_text_and_tool_use() -> None:
    raw = SimpleNamespace(
        model="claude-sonnet-5-5",
        stop_reason="tool_use",
        content=[
            _block(type="text", text="Checking."),
            _block(type="tool_use", id="tu_1", name="get_po", input={"key": "po.a"}),
        ],
        usage=SimpleNamespace(
            input_tokens=120,
            output_tokens=30,
            cache_creation_input_tokens=None,
            cache_read_input_tokens=100,
        ),
        stop_details=None,
    )
    out = response_from_sdk(raw, "fallback")
    assert out.model == "claude-sonnet-5-5"
    assert out.stop_reason == "tool_use"
    assert out.text == "Checking."
    assert out.tool_uses == (ToolUse(id="tu_1", name="get_po", input={"key": "po.a"}),)
    assert out.usage == Usage(
        input_tokens=120,
        output_tokens=30,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=100,
    )
    assert out.stop_details is None
    assert out.content[1] == {
        "type": "tool_use",
        "id": "tu_1",
        "name": "get_po",
        "input": {"key": "po.a"},
    }


def test_response_from_sdk_uses_fallback_model_and_keeps_refusal_details() -> None:
    raw = SimpleNamespace(
        model=None,
        stop_reason="refusal",
        content=[],
        usage=SimpleNamespace(input_tokens=1, output_tokens=0),
        stop_details=SimpleNamespace(type="refusal", category="cyber", explanation=None),
    )
    out = response_from_sdk(raw, "fallback-model")
    assert out.model == "fallback-model"
    assert out.stop_reason == "refusal"
    assert out.stop_details == {"type": "refusal", "category": "cyber", "explanation": None}
    assert out.usage.cache_read_input_tokens == 0


def test_response_blocks_with_model_dump_are_kept_unchanged() -> None:
    class Block:
        type = "thinking"

        def model_dump(self, mode: str = "python", exclude_none: bool = False) -> dict[str, Any]:
            return {"type": "thinking", "thinking": "", "signature": "sig"}

    raw = SimpleNamespace(
        model="m",
        stop_reason="end_turn",
        content=[Block()],
        usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        stop_details=SimpleNamespace(model_dump=lambda mode="python": {"type": "refusal"}),
    )
    out = response_from_sdk(raw, "m")
    assert out.content == [{"type": "thinking", "thinking": "", "signature": "sig"}]
    assert out.stop_details == {"type": "refusal"}


class _FakeMessages:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result


class _FakeSdk:
    def __init__(self, messages: _FakeMessages) -> None:
        self.messages = messages


def test_call_sdk_sends_the_built_kwargs_and_parses_the_answer() -> None:
    raw = SimpleNamespace(
        model="m",
        stop_reason="end_turn",
        content=[_block(type="text", text="{}")],
        usage=SimpleNamespace(input_tokens=5, output_tokens=2),
        stop_details=None,
    )
    messages = _FakeMessages(result=raw)
    out = call_sdk(_FakeSdk(messages), "m", _request())
    assert out.text == "{}"
    assert messages.calls[0]["model"] == "m"
    assert "temperature" not in messages.calls[0]


def test_call_sdk_maps_api_errors_without_their_message() -> None:
    request = httpx2.Request("POST", "https://example.invalid/v1/messages")
    response = httpx2.Response(429, request=request)
    error = anthropic.RateLimitError("secret prompt text echoed", response=response, body=None)
    with pytest.raises(ModelCallError) as info:
        call_sdk(_FakeSdk(_FakeMessages(error=error)), "m", _request())
    assert info.value.status_code == 429
    assert info.value.error_type == "RateLimitError"
    assert "secret prompt text" not in str(info.value)


def test_call_sdk_maps_connection_errors_without_a_status() -> None:
    request = httpx2.Request("POST", "https://example.invalid/v1/messages")
    error = anthropic.APIConnectionError(request=request)
    with pytest.raises(ModelCallError) as info:
        call_sdk(_FakeSdk(_FakeMessages(error=error)), "m", _request())
    assert info.value.status_code is None
    assert info.value.error_type == "APIConnectionError"


def test_make_response_builds_text_and_tool_blocks() -> None:
    resp = make_response(
        model="fake",
        text="hi",
        tool_uses=(ToolUse(id="t1", name="get_po", input={"key": "po.x"}),),
        stop_reason="tool_use",
        usage=Usage(input_tokens=3, output_tokens=4),
    )
    assert isinstance(resp, ModelResponse)
    assert [b["type"] for b in resp.content] == ["text", "tool_use"]
    assert resp.usage.prompt_tokens() == 3
