"""FastAPI dependencies of the BFF: settings, the database connection, the session, CSRF, admin."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import Depends, Request

from ct_webapi import auth
from ct_webapi.auth import SessionUser
from ct_webapi.config import Settings
from ct_webapi.errors import ApiError
from ct_webapi.limits import TokenBucket

ADMIN_ROLE = "AP_MANAGER"


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_conn(request: Request) -> Iterator[Any]:
    """One pooled connection for the request (ct_web, read-only, see ct_webapi.db)."""
    pool = request.app.state.pool
    with pool.connection() as conn:
        yield conn


def current_user(request: Request) -> SessionUser:
    """The signed-in user from the cookie, or 401 UNAUTHENTICATED."""
    token = request.cookies.get(auth.SESSION_COOKIE)
    if not token:
        raise ApiError(401, "UNAUTHENTICATED")
    settings: Settings = request.app.state.settings
    user = auth.read_token(settings.session_secret, token, now=int(time.time()))
    if user is None:
        raise ApiError(401, "UNAUTHENTICATED")
    return user


def require_csrf(
    request: Request,
    user: Annotated[SessionUser, Depends(current_user)],
) -> SessionUser:
    """For every mutating call: the X-CT-CSRF header must equal the session's token."""
    if not auth.csrf_matches(user, request.headers.get(auth.CSRF_HEADER)):
        raise ApiError(403, "CSRF_FAILED")
    return user


def require_manager(
    user: Annotated[SessionUser, Depends(current_user)],
) -> SessionUser:
    """The admin reads: AP_MANAGER only, else 403 FORBIDDEN."""
    if ADMIN_ROLE not in user.roles:
        raise ApiError(403, "FORBIDDEN")
    return user


def spend_token(request: Request, bucket: str, key: str) -> None:
    """One token from the named bucket of the app (ct_webapi.limits), or 429 RATE_LIMITED."""
    buckets: dict[str, TokenBucket] = request.app.state.buckets
    if not buckets[bucket].take(key):
        raise ApiError(429, "RATE_LIMITED")


def client_key(request: Request) -> str:
    """Where a request comes from, for the buckets that run before any session exists."""
    return request.client.host if request.client is not None else "unknown"
