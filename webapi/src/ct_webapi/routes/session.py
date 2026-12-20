"""Session routes: dev sign-in list, sign-in, session read and sign-out (API_CONTRACT.md)."""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ct_webapi import auth
from ct_webapi.auth import SessionUser
from ct_webapi.config import Settings
from ct_webapi.deps import (
    current_user,
    get_conn,
    get_settings,
    require_csrf,
    spend_token,
)
from ct_webapi.errors import ApiError

router = APIRouter(prefix="/api", tags=["session"])

USERS_SQL = "SELECT user_code, roles FROM ops.action_authority WHERE enabled ORDER BY user_code"
PERSON_SQL = (
    "SELECT user_code, roles, limit_eur FROM ops.action_authority WHERE user_code = %s AND enabled"
)


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_code: str = Field(pattern=r"^[a-z][a-z0-9.]{0,63}$")


def session_view(user: SessionUser, settings: Settings) -> dict[str, Any]:
    """The session as the UI sees it: no cookie, no secret, the CSRF token for the header."""
    return {
        "user_code": user.user_code,
        "roles": sorted(user.roles),
        "limit_eur": None if user.limit_eur is None else f"{user.limit_eur:.2f}",
        "clock_admin": user.user_code in settings.clock_admins,
        "csrf": user.csrf,
    }


def _set_cookie(response: Response, settings: Settings, user: SessionUser) -> None:
    token = auth.issue_token(settings.session_secret, user, now=int(time.time()))
    response.set_cookie(
        key=auth.SESSION_COOKIE,
        value=token,
        max_age=auth.SESSION_SECONDS,
        path="/",
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


@router.get("/users")
def list_users(conn: Annotated[Any, Depends(get_conn)]) -> list[dict[str, Any]]:
    rows = conn.execute(USERS_SQL).fetchall()
    return [{"user_code": str(code), "roles": sorted(roles)} for code, roles in rows]


@router.post("/session")
def sign_in(
    body: SignIn,
    request: Request,
    response: Response,
    conn: Annotated[Any, Depends(get_conn)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    # there is no session yet, and every browser shares one address: the bucket is per person
    # named in the request (review finding 4; per address it was one bucket for everyone)
    spend_token(request, "session", body.user_code)
    row = conn.execute(PERSON_SQL, (body.user_code,)).fetchone()
    if row is None:
        raise ApiError(401, "UNKNOWN_PERSON")
    code, roles, limit = row
    user = SessionUser(
        user_code=str(code),
        roles=frozenset(str(role) for role in roles),
        limit_eur=None if limit is None else Decimal(str(limit)),
        csrf=auth.new_csrf(),
    )
    _set_cookie(response, settings, user)
    return session_view(user, settings)


@router.get("/session")
def read_session(
    user: Annotated[SessionUser, Depends(current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    return session_view(user, settings)


@router.delete("/session", status_code=204)
def sign_out(
    request: Request,
    response: Response,
    user: Annotated[SessionUser, Depends(require_csrf)],
) -> Response:
    # a copied cookie and any open event stream of this session end here, not at the 8 h expiry
    request.app.state.revoked.revoke(user.csrf, now=int(time.time()))
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    response.status_code = 204
    return response
