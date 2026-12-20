"""Replay of recorded live answers, with no network (`make eval-offline`, CI on every PR).

A recording stores responses only, keyed by the request hash (`request_sha256`). It never stores
headers, keys or the raw request body. `RecordingClient` wraps a live client to write one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

from ct_assistant.model.base import (
    ModelClient,
    ModelError,
    ModelRequest,
    ModelResponse,
    request_sha256,
)

REPLAY_FORMAT: Final = "ct-assistant-replay-v1"


class ReplayMiss(ModelError):
    """The request was never recorded. The offline eval must be re-recorded, not guessed."""


class ReplayClient:
    provider: str = "replay"

    def __init__(self, entries: dict[str, dict[str, Any]], model: str) -> None:
        self.model = model
        self._entries = entries

    @classmethod
    def from_file(cls, path: Path, model: str) -> ReplayClient:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ModelError("replay file is missing or not valid JSON") from None
        if data.get("format") != REPLAY_FORMAT:
            raise ModelError("replay file has an unknown format")
        if data.get("model") != model:
            raise ModelError("replay file was recorded for another model")
        return cls(dict(data.get("entries", {})), model)

    def create(self, request: ModelRequest) -> ModelResponse:
        key = request_sha256(self.model, request)
        entry = self._entries.get(key)
        if entry is None:
            raise ReplayMiss(f"no recorded answer for request {key[:12]}")
        return ModelResponse.from_dict(entry)


class RecordingClient:
    """Calls the live client and keeps each response for `write`."""

    def __init__(self, inner: ModelClient) -> None:
        self._inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.entries: dict[str, dict[str, Any]] = {}

    def create(self, request: ModelRequest) -> ModelResponse:
        response = self._inner.create(request)
        self.entries[request_sha256(self.model, request)] = response.to_dict()
        return response

    def write(self, path: Path, model: str | None = None) -> None:
        recorded_model = model or self.model
        payload = {"format": REPLAY_FORMAT, "model": recorded_model, "entries": self.entries}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, sort_keys=True, indent=1, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
