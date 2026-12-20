"""Request limits of the BFF (review finding 4): a 16 KB body cap, a 2,000-character cap on each
text parameter, and a per-key token bucket (5 a second, burst 10) on the pre-check and on sign-in.

The body cap is a pure ASGI middleware: it reads the body up to the cap, answers 413
PAYLOAD_TOO_LARGE past it, and otherwise hands the app the same bytes again. The bucket is in
memory, per process, so a restart resets it (the BFF runs as one process on loopback).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES: Final = 16 * 1024
MAX_PARAM_CHARS: Final = 2000
RATE_PER_S: Final = 5.0
BURST: Final = 10.0
_MAX_TRACKED_KEYS: Final = 10_000


class TokenBucket:
    """Each key holds up to `burst` tokens and gets `rate` back per second. `take` spends one."""

    def __init__(
        self,
        *,
        rate: float,
        burst: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rate = rate
        self._burst = burst
        self._clock = clock
        self._state: dict[str, tuple[float, float]] = {}

    def take(self, key: str) -> bool:
        now = self._clock()
        if len(self._state) >= _MAX_TRACKED_KEYS and key not in self._state:
            self._forget_idle(now)
        tokens, last = self._state.get(key, (self._burst, now))
        tokens = min(self._burst, tokens + (now - last) * self._rate)
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._state[key] = (tokens, now)
        return allowed

    def _forget_idle(self, now: float) -> None:
        """Drop the keys that have been full long enough to be full again (they start full)."""
        horizon = now - self._burst / self._rate
        for key in [k for k, (_, last) in self._state.items() if last < horizon]:
            del self._state[key]


class BodyLimit:
    """Refuses a request whose body is over `limit` bytes with 413 PAYLOAD_TOO_LARGE."""

    def __init__(self, app: ASGIApp, *, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if _declared_length(scope) > self.limit:
            await _too_large(send)
            return
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # the client left before the body was complete
            chunk = bytes(message.get("body", b""))
            total += len(chunk)
            if total > self.limit:
                await _too_large(send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _declared_length(scope: Scope) -> int:
    for name, value in scope.get("headers", []):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return 0
    return 0


async def _too_large(send: Send) -> None:
    body = json.dumps({"reason_code": "PAYLOAD_TOO_LARGE"}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
