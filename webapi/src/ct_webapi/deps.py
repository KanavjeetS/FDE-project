"""FastAPI dependencies of the BFF: settings, the database connection, the session, CSRF, admin."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Request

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
    user = live_user(request.app, request.cookies.get(auth.SESSION_COOKIE))
    if user is None:
        raise ApiError(401, "UNAUTHENTICATED")
    return user


def live_user(app: FastAPI, token: str | None) -> SessionUser | None:
    """The user of a valid, unexpired token whose session was not signed out, else None. Used by
    the requests and by each look of an open event stream."""
    if not token:
        return None
    settings: Settings = app.state.settings
    now = int(time.time())
    user = auth.read_token(settings.session_secret, token, now=now)
    if user is None or app.state.revoked.is_revoked(user.csrf, now=now):
        return None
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
    """One token from the named bucket of the app (ct_webapi.limits), or 429 RATE_LIMITED. The key
    is the person, never the client address: every browser reaches the BFF from 127.0.0.1, and a
    session's CSRF token is new at each sign-in, so neither would limit anyone."""
    buckets: dict[str, TokenBucket] = request.app.state.buckets
    if not buckets[bucket].take(key):
        raise ApiError(429, "RATE_LIMITED")
