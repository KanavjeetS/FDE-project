"""The Bedrock client (Messages API endpoint, `bedrock-mantle`), through the Anthropic SDK.

`model` is the inference profile id from BEDROCK_INFERENCE_PROFILE (or a Bedrock model id). The
client does not invent an id: a wrong profile fails the probe in `select.py`, not in a run.
"""

from __future__ import annotations

from typing import Any, Final

import anthropic

from ct_assistant.model.base import ModelRequest, ModelResponse, call_sdk

PROVIDER: Final = "bedrock"


class BedrockClient:
    provider: str = PROVIDER

    def __init__(self, model: str, aws_region: str, *, sdk: Any | None = None) -> None:
        self.model = model
        if sdk is None:
            sdk = anthropic.AnthropicBedrockMantle(aws_region=aws_region)
        self._sdk = sdk

    def create(self, request: ModelRequest) -> ModelResponse:
        return call_sdk(self._sdk, self.model, request)
