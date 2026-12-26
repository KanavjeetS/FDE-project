"""Local transport boundary for the explicitly passwordless developer workbench.

This is NOT an identity provider. Never expose the role picker through any public
tunnel or reverse proxy (including one that silently rewrites every origin header).
"""

from __future__ import annotations

import re
from ipaddress import ip_address
from typing import Final

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_HOST: Final = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?", re.ASCII)
_PROXY_HEADERS: Final = frozenset(
    {
        b"forwarded",
        b"x-real-ip",
        b"x-forwarded-for",
        b"x-forwarded-host",
        b"x-forwarded-proto",
        b"x-forwarded-port",
    }
)


def accepts_local(scope: Scope) -> bool:
    peer = scope.get("client")
    if not peer:
        return False
    try:
        if not ip_address(peer[0]).is_loopback:
            return False
    except ValueError:
        return False
    headers: dict[bytes, list[bytes]] = {}
    for key, value in scope.get("headers", ()):
        key = key.lower()
        if key in _PROXY_HEADERS:
            return False
        if key in {b"host", b"origin", b"sec-fetch-site", b"sec-fetch-mode"}:
            headers.setdefault(key, []).append(value)
    if any(len(values) != 1 for values in headers.values()):
        return False
    try:
        host = headers.get(b"host", [b""])[0].decode("ascii").lower()
    except UnicodeDecodeError:
        return False
    match = _HOST.fullmatch(host)
    if match is None or (match[1] and not 1 <= int(match[1]) <= 65535):
        return False
    if headers.get(b"sec-fetch-site") == [b"cross-site"]:
        return False
    origin = headers.get(b"origin")
    if origin:
        expected = f"{scope['scheme']}://{host}".encode("ascii")
        return origin[0].lower() == expected
    # Browser writes must include their source origin. A localhost CLI need not
    # manufacture browser metadata; neither origin nor Host proves identity.
    return b"sec-fetch-mode" not in headers or scope.get("method") in {"GET", "HEAD", "OPTIONS"}


class LocalDevBoundary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not accepts_local(scope):
            await JSONResponse(
                {"reason_code": "LOCAL_DEVELOPMENT_ONLY"},
                status_code=403,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)
