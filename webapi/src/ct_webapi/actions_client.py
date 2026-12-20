"""The HTTP client of the action service: the only way the BFF reaches a write (ADR-7, W3).

The bearer is set on each request from the BFF's environment and is never stored in a response,
a log line or an exception message. A transport failure raises ActionsUnavailable with no detail.
"""

from __future__ import annotations

from typing import Any

import httpx

DEFAULT_TIMEOUT_S = 10.0


class ActionsUnavailable(Exception):
    """The action service did not answer (network, timeout). Carries no detail."""


class ActionsClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self._token = token
        self._http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def precheck(self, action_type: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self._post(f"/actions/{action_type}/precheck", body)

    def webhook(
        self, action_type: str, body: dict[str, Any], of_action_id: str
    ) -> tuple[int, dict[str, Any]]:
        return self._post(f"/actions/{action_type}", body, extra={"Idempotency-Key": of_action_id})

    def triage(self, body: dict[str, Any], of_action_id: str) -> tuple[int, dict[str, Any]]:
        return self._post("/triage", body, extra={"Idempotency-Key": of_action_id})

    def clock(self, body: dict[str, Any], of_action_id: str) -> tuple[int, dict[str, Any]]:
        return self._post("/clock", body, extra={"Idempotency-Key": of_action_id})

    def close(self) -> None:
        self._http.close()

    def _post(
        self, path: str, body: dict[str, Any], *, extra: dict[str, str] | None = None
    ) -> tuple[int, dict[str, Any]]:
        headers = {"Authorization": f"Bearer {self._token}", **(extra or {})}
        try:
            response = self._http.post(path, json=body, headers=headers)
        except httpx.HTTPError:
            raise ActionsUnavailable("the action service did not answer") from None
        try:
            payload: Any = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return response.status_code, payload
