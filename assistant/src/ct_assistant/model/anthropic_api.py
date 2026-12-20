"""The Claude API client (`ANTHROPIC_API_KEY`), through the Anthropic SDK."""

from __future__ import annotations

from typing import Any, Final

import anthropic
from pydantic import SecretStr

from ct_assistant.model.base import ModelRequest, ModelResponse, call_sdk

PROVIDER: Final = "anthropic"
DEFAULT_TIMEOUT_S: Final = 120.0


class AnthropicClient:
    provider: str = PROVIDER

    def __init__(
        self,
        model: str,
        api_key: str | SecretStr,
        *,
        sdk: Any | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.model = model
        if sdk is None:
            key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
            sdk = anthropic.Anthropic(api_key=key, timeout=timeout_s, max_retries=2)
        self._sdk = sdk

    def create(self, request: ModelRequest) -> ModelResponse:
        return call_sdk(self._sdk, self.model, request)
