"""The dev session of the BFF (PHASE_6_PLAN W6): a signed, HttpOnly cookie and a CSRF token.

The cookie is `base64url(json payload) "." base64url(HMAC-SHA256(secret, payload part))`.
The payload
holds the user code, the roles and the limit copied from ops.action_authority at sign-in, the CSRF
token and the expiry. Nothing is stored on the server, so a restart does not end a session by
itself; the secret must stay the same. A token is refused when its signature, its expiry or the
type of any field is wrong. The roles only shape the UI: the action service decides.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Final

SESSION_COOKIE: Final = "ct_session"
CSRF_HEADER: Final = "X-CT-CSRF"
SESSION_SECONDS: Final = 8 * 3600
KNOWN_ROLES: Final = frozenset({"AP_CLERK", "AP_MANAGER", "BUYER", "APPROVER"})
_USER_CODE: Final = re.compile(r"[a-z][a-z0-9.]{0,63}")


@dataclass(frozen=True)
class SessionUser:
    user_code: str
    roles: frozenset[str]
    limit_eur: Decimal | None
    csrf: str


def new_csrf() -> str:
    """A random CSRF token (256 bits, URL-safe)."""
    return secrets.token_urlsafe(32)


class Revocations:
    """The sessions signed out in this process. A token is stateless and stays valid until its
    expiry, so sign-out records the session's CSRF token here; a copied cookie is then refused and
    an open event stream ends at its next look. An entry is kept for SESSION_SECONDS, the longest
    a session can live, and then dropped."""

    def __init__(self) -> None:
        self._until: dict[str, int] = {}
        self._lock = threading.Lock()

    def revoke(self, csrf: str, *, now: int) -> None:
        with self._lock:
            self._prune(now)
            self._until[csrf] = now + SESSION_SECONDS

    def is_revoked(self, csrf: str, *, now: int) -> bool:
        with self._lock:
            until = self._until.get(csrf)
            return until is not None and until > now

    def _prune(self, now: int) -> None:
        for csrf in [key for key, until in self._until.items() if until <= now]:
            del self._until[csrf]


def issue_token(secret: bytes, user: SessionUser, *, now: int) -> str:
    """The signed cookie value for `user`, valid for SESSION_SECONDS from `now` (epoch seconds)."""
    payload: dict[str, Any] = {
        "u": user.user_code,
        "r": sorted(user.roles),
        "l": None if user.limit_eur is None else str(user.limit_eur),
        "c": user.csrf,
        "x": now + SESSION_SECONDS,
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{body}.{_sign(secret, body)}"


def read_token(secret: bytes, token: str, *, now: int) -> SessionUser | None:
    """The user of a valid, unexpired token, or None. Never raises on a bad token."""
    body, dot, signature = token.partition(".")
    if not dot or not body or not signature or not token.isascii():
        return None
    if not hmac.compare_digest(_sign(secret, body).encode("ascii"), signature.encode("ascii")):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return _user_from(payload, now)


def csrf_matches(user: SessionUser, supplied: str | None) -> bool:
    """True when the header value is the session's CSRF token (constant-time compare)."""
    if supplied is None:
        return False
    return hmac.compare_digest(user.csrf.encode("utf-8"), supplied.encode("utf-8"))


def _user_from(payload: object, now: int) -> SessionUser | None:
    if not isinstance(payload, dict):
        return None
    user_code, roles, limit, csrf, expires = (
        payload.get("u"),
        payload.get("r"),
        payload.get("l"),
        payload.get("c"),
        payload.get("x"),
    )
    if not isinstance(user_code, str) or _USER_CODE.fullmatch(user_code) is None:
        return None
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        return None
    if not set(roles) <= KNOWN_ROLES:
        return None
    try:
        limit_eur = _limit(limit)
    except ValueError:
        return None
    if not isinstance(csrf, str) or not csrf:
        return None
    if type(expires) is not int or expires <= now:
        return None
    return SessionUser(user_code, frozenset(roles), limit_eur, csrf)


def _limit(value: object) -> Decimal | None:
    """The limit as a Decimal, None when absent; ValueError when it is not a number."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("limit is not text")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("limit is not a number") from exc


def _sign(secret: bytes, body: str) -> str:
    digest = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
    return _b64(digest)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
