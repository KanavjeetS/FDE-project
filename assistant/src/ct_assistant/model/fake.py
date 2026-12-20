"""Scripted client for unit tests and offline runs. It never touches the network."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable

from ct_assistant.model.base import ModelError, ModelRequest, ModelResponse

ScriptItem = ModelResponse | BaseException


class FakeClient:
    """Returns scripted answers in order and keeps every request it was sent."""

    provider: str = "fake"

    def __init__(self, model: str = "fake-model", script: Iterable[ScriptItem] = ()) -> None:
        self.model = model
        self.requests: list[ModelRequest] = []
        self._script: deque[ScriptItem] = deque(script)

    def push(self, item: ScriptItem) -> None:
        self._script.append(item)

    def create(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if not self._script:
            raise ModelError("fake script exhausted")
        item = self._script.popleft()
        if isinstance(item, BaseException):
            raise item
        return item
