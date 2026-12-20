"""The model protocol, request and response shapes, and the Messages API wire mapping.

Wire rules (PHASE_7_PLAN D2, claude-api skill, live docs of 19 Dec 2026):
- No `temperature`, `top_p` or `top_k`: sonnet-5-5 and haiku-5-5 reject non-default values.
- No `tool_choice`: forced `any`/`tool` returns 400 on these models. Tools use `auto`, strict.
- No `thinking` field: omitted, these models run adaptive thinking by default.
- `output_config.effort` pins depth; `output_config.format` is the JSON schema of the final answer.
Error messages never carry request or response content (an echoed prompt may hold client data).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

import anthropic

Effort = Literal["low", "medium", "high", "xhigh", "max"]
EFFORTS: Final[tuple[str, ...]] = ("low", "medium", "high", "xhigh", "max")


class ModelError(Exception):
    """Base for model-layer failures. The message carries no request or response content."""


class ModelCallError(ModelError):
    """The provider call failed. Only the error class and status code are kept."""

    def __init__(self, error_type: str, status_code: int | None = None) -> None:
        detail = f" (HTTP {status_code})" if status_code is not None else ""
        super().__init__(f"model call failed: {error_type}{detail}")
        self.error_type = error_type
        self.status_code = status_code


@dataclass(frozen=True)
class Usage:
    """Token counts as the API reports them. `prompt_tokens` is all input, cached or not."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens


@dataclass(frozen=True)
class ToolUse:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ModelRequest:
    """One model turn. Tool definitions are closed JSON schemas (`additionalProperties: false`)."""

    system: str
    messages: list[dict[str, Any]]
    max_tokens: int
    effort: Effort
    tools: list[dict[str, Any]] = field(default_factory=list)
    output_schema: dict[str, Any] | None = None


@dataclass(frozen=True)
class ModelResponse:
    """One model answer. `content` keeps every block as the API sent it, for replaying the turn."""

    model: str
    stop_reason: str | None
    content: list[dict[str, Any]]
    text: str
    tool_uses: tuple[ToolUse, ...]
    usage: Usage
    stop_details: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "stop_reason": self.stop_reason,
            "content": self.content,
            "text": self.text,
            "tool_uses": [{"id": t.id, "name": t.name, "input": t.input} for t in self.tool_uses],
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "cache_creation_input_tokens": self.usage.cache_creation_input_tokens,
                "cache_read_input_tokens": self.usage.cache_read_input_tokens,
            },
            "stop_details": self.stop_details,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelResponse:
        usage = data["usage"]
        return cls(
            model=str(data["model"]),
            stop_reason=data.get("stop_reason"),
            content=list(data["content"]),
            text=str(data["text"]),
            tool_uses=tuple(
                ToolUse(id=t["id"], name=t["name"], input=dict(t["input"]))
                for t in data.get("tool_uses", [])
            ),
            usage=Usage(
                input_tokens=int(usage["input_tokens"]),
                output_tokens=int(usage["output_tokens"]),
                cache_creation_input_tokens=int(usage.get("cache_creation_input_tokens", 0)),
                cache_read_input_tokens=int(usage.get("cache_read_input_tokens", 0)),
            ),
            stop_details=data.get("stop_details"),
        )


class ModelClient(Protocol):
    """What the run and the eval call. `provider` and `model` are recorded on every run."""

    provider: str
    model: str

    def create(self, request: ModelRequest) -> ModelResponse: ...


def request_sha256(model: str, request: ModelRequest) -> str:
    """Hash of everything that shapes the answer. Replay recordings are keyed by it."""
    canonical = {
        "model": model,
        "system": request.system,
        "messages": request.messages,
        "tools": request.tools,
        "output_schema": request.output_schema,
        "max_tokens": request.max_tokens,
        "effort": request.effort,
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _strict_tool(tool: dict[str, Any]) -> dict[str, Any]:
    schema = tool["input_schema"]
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise ValueError(
            f"tool {tool.get('name')!r} needs an object schema with additionalProperties false"
        )
    return {
        "name": tool["name"],
        "description": tool["description"],
        "input_schema": schema,
        "strict": True,
    }


def build_messages_kwargs(model: str, request: ModelRequest) -> dict[str, Any]:
    """The keyword arguments of `messages.create`. Nothing here can set sampling or force a tool."""
    if request.effort not in EFFORTS:
        raise ValueError(f"effort must be one of {', '.join(EFFORTS)}")
    if request.max_tokens < 1:
        raise ValueError("max_tokens must be at least 1")
    output_config: dict[str, Any] = {"effort": request.effort}
    if request.output_schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": request.output_schema}
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": request.max_tokens,
        "messages": request.messages,
        "output_config": output_config,
    }
    if request.system:
        kwargs["system"] = request.system
    if request.tools:
        kwargs["tools"] = [_strict_tool(tool) for tool in request.tools]
    return kwargs


def _block_dict(block: Any) -> dict[str, Any]:
    if hasattr(block, "model_dump"):
        dumped: dict[str, Any] = block.model_dump(mode="json", exclude_none=True)
        return dumped
    kind = getattr(block, "type", None)
    if kind == "text":
        return {"type": "text", "text": block.text}
    if kind == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    return {"type": str(kind)}


def response_from_sdk(raw: Any, fallback_model: str) -> ModelResponse:
    """Map an SDK message to `ModelResponse`. Thinking blocks are kept to replay the turn."""
    blocks = [_block_dict(block) for block in raw.content]
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    tool_uses = tuple(
        ToolUse(id=b["id"], name=b["name"], input=dict(b["input"]))
        for b in blocks
        if b.get("type") == "tool_use"
    )
    usage = raw.usage
    stop_details: dict[str, Any] | None = None
    if getattr(raw, "stop_details", None) is not None:
        details = raw.stop_details
        if hasattr(details, "model_dump"):
            stop_details = details.model_dump(mode="json")
        else:
            stop_details = {
                "type": details.type,
                "category": details.category,
                "explanation": details.explanation,
            }
    return ModelResponse(
        model=raw.model or fallback_model,
        stop_reason=raw.stop_reason,
        content=blocks,
        text=text,
        tool_uses=tool_uses,
        usage=Usage(
            input_tokens=int(usage.input_tokens or 0),
            output_tokens=int(usage.output_tokens or 0),
            cache_creation_input_tokens=int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
            cache_read_input_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
        ),
        stop_details=stop_details,
    )


def call_sdk(sdk: Any, model: str, request: ModelRequest) -> ModelResponse:
    """Send one turn through an Anthropic SDK client (Claude API or Bedrock Mantle)."""
    kwargs = build_messages_kwargs(model, request)
    try:
        raw = sdk.messages.create(**kwargs)
    except anthropic.APIStatusError as exc:
        raise ModelCallError(type(exc).__name__, exc.status_code) from None
    except anthropic.APIError as exc:
        raise ModelCallError(type(exc).__name__) from None
    return response_from_sdk(raw, model)


def make_response(
    *,
    model: str,
    text: str = "",
    tool_uses: tuple[ToolUse, ...] = (),
    stop_reason: str | None = "end_turn",
    usage: Usage | None = None,
) -> ModelResponse:
    """Build a response by hand, for fakes and recordings."""
    content: list[dict[str, Any]] = []
    if text:
        content.append({"type": "text", "text": text})
    for tool in tool_uses:
        content.append({"type": "tool_use", "id": tool.id, "name": tool.name, "input": tool.input})
    return ModelResponse(
        model=model,
        stop_reason=stop_reason,
        content=content,
        text=text,
        tool_uses=tool_uses,
        usage=usage or Usage(),
    )
