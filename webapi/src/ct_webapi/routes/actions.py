"""The action proxy (PHASE_6_PLAN section 4, API_CONTRACT.md "Actions" and "Triage").

The BFF shapes the request and maps the answer; the action service decides authority. The acting
user is always the session user (`actor_id`); the bearer token stays on the server (ActionsClient).
Only the documented fields of the service's answer go back to the browser.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ct_webapi.actions_client import ActionsUnavailable
from ct_webapi.auth import SessionUser
from ct_webapi.deps import (
    ADMIN_ROLE,
    current_user,
    get_conn,
    require_csrf,
    spend_token,
)
from ct_webapi.errors import ApiError
from ct_webapi.fmt import iso
from ct_webapi.limits import MAX_PARAM_CHARS
from ct_webapi.reference import (
    ACTION_PARAMS,
    ACTION_TARGET,
    ACTIONS_ID,
    EXCEPTION_ID,
    IDENTITY_PARAMS,
)

router = APIRouter(prefix="/api", tags=["actions"])

ACTIONS_ID_PATTERN: Final = f"^{ACTIONS_ID.pattern}$"
EXCEPTION_PATTERN: Final = f"^{EXCEPTION_ID.pattern}$"
LABELS: Final = ("WITHIN_TOLERANCE", "KNOWN_SUPPLIER_PRACTICE", "DATA_ERROR")
ERP_SQL: Final = """
SELECT external_name FROM ont.external_id
WHERE system = 'erpnext' AND object_key = %(key)s AND external_type = %(type)s
LIMIT 1
"""
LEDGER_SQL: Final = """
SELECT a.id, a.state, a.reason, a.requester_id, a.approver_id
FROM ops.webhook_request w LEFT JOIN ont.action a ON a.id = w.action_id
WHERE w.of_action_id = %(of)s
"""
TRIAGE_FIELDS: Final = ("status", "action_id", "state", "reason_code", "audit_id")
# the browser's Idempotency-Key of a triage or clock write: one per user intent (review finding 5)
CLIENT_KEY_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,127}")


class ActionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: str = Field(max_length=40)
    target_key: str = Field(max_length=200, pattern=ACTIONS_ID_PATTERN)
    exception_id: str | None = Field(default=None, max_length=200, pattern=EXCEPTION_PATTERN)
    params: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def _short_text(
        cls, params: dict[str, str | int | float | bool | None]
    ) -> dict[str, str | int | float | bool | None]:
        """Each text parameter is at most MAX_PARAM_CHARS characters (review finding 4)."""
        for value in params.values():
            if isinstance(value, str) and len(value) > MAX_PARAM_CHARS:
                raise ValueError("a parameter is too long")
        return params


class TriageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception_id: str = Field(max_length=200, pattern=EXCEPTION_PATTERN)
    op: Literal["assign", "snooze", "dismiss"]
    label: Literal["WITHIN_TOLERANCE", "KNOWN_SUPPLIER_PRACTICE", "DATA_ERROR"] | None = None
    until: datetime | None = None
    note: str | None = Field(default=None, max_length=500)


class ClockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["freeze", "advance"]
    value: int | None = Field(default=None, ge=1, le=3650)


@router.post("/actions/precheck")
def precheck(
    body: ActionIn,
    request: Request,
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(require_csrf)],
) -> dict[str, Any]:
    # per person: a new sign-in gives a new CSRF token, which must not give a new burst
    spend_token(request, "precheck", user.user_code)
    action = _known_action(body.action_type)
    _no_named_identity(body)
    webhook = _webhook_body(conn, action, body, user.user_code)
    status, answer = _call(request.app.state.actions.precheck, action, webhook)
    if status != 200:
        raise ApiError(502, "ACTIONS_UNAVAILABLE")
    return {
        "ok": bool(answer.get("ok")),
        "reason_code": answer.get("reason_code"),
        "message": answer.get("message"),
    }


@router.post("/actions", status_code=202)
def submit(
    body: ActionIn,
    request: Request,
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(require_csrf)],
) -> JSONResponse:
    action = _known_action(body.action_type)
    _no_named_identity(body)
    of_action_id = f"wb-{uuid.uuid4().hex}"
    webhook = _webhook_body(conn, action, body, user.user_code)
    webhook["of_action_id"] = of_action_id
    status, answer = _call(request.app.state.actions.webhook, action, webhook, of_action_id)
    if status == 202:
        return JSONResponse(
            {"of_action_id": of_action_id, "status": "accepted", "reason_code": None},
            status_code=202,
        )
    if status == 409:
        return JSONResponse(
            {
                "of_action_id": of_action_id,
                "status": "refused",
                "reason_code": answer.get("reason_code"),
            },
            status_code=409,
        )
    raise ApiError(502, "ACTIONS_UNAVAILABLE")


@router.get("/actions/{of_action_id}")
def action_state(
    of_action_id: Annotated[
        str, Path(alias="of_action_id", pattern=ACTIONS_ID_PATTERN, max_length=200)
    ],
    conn: Annotated[Any, Depends(get_conn)],
    user: Annotated[SessionUser, Depends(current_user)],
) -> dict[str, Any]:
    row = conn.execute(LEDGER_SQL, {"of": of_action_id}).fetchone()
    # not found and not yours look the same (review finding 6): 404 for both
    if row is None or not _may_read(user, row[3], row[4]):
        raise ApiError(404, "ACTION_NOT_FOUND")
    action_id, state, reason = row[0], row[1], row[2]
    return {
        "of_action_id": of_action_id,
        "action_id": None if action_id is None else str(action_id),
        # the webhook was accepted but the action row is not written yet
        "state": "ACCEPTED" if state is None else str(state),
        "reason": reason,
    }


@router.post("/triage")
def triage(
    body: TriageIn,
    request: Request,
    user: Annotated[SessionUser, Depends(require_csrf)],
) -> JSONResponse:
    _check_triage(body)
    payload: dict[str, Any] = {
        "exception_id": body.exception_id,
        "op": body.op,
        "actor_id": user.user_code,
    }
    if body.label is not None:
        payload["label"] = body.label
    if body.until is not None:
        payload["until"] = iso(body.until)
    if body.note is not None:
        payload["note"] = body.note
    status, answer = _call(request.app.state.actions.triage, payload, _write_key(request, user))
    if status == 404:
        raise ApiError(404, "EXCEPTION_NOT_FOUND")
    return _passthrough(status, answer)


@router.post("/admin/clock")
def clock(
    body: ClockIn,
    request: Request,
    user: Annotated[SessionUser, Depends(require_csrf)],
) -> JSONResponse:
    if body.op == "advance" and body.value is None:
        raise ApiError(422, "INVALID_REQUEST", field="value")
    if body.op == "freeze" and body.value is not None:
        raise ApiError(422, "INVALID_REQUEST", field="value")
    payload: dict[str, Any] = {"actor_id": user.user_code, "op": body.op}
    if body.value is not None:
        payload["value"] = body.value
    status, answer = _call(request.app.state.actions.clock, payload, _write_key(request, user))
    return _passthrough(status, answer)


def _known_action(action_type: str) -> str:
    if action_type not in ACTION_TARGET:
        raise ApiError(422, "INVALID_REQUEST", field="action_type")
    return action_type


def _no_named_identity(body: ActionIn) -> None:
    """Refuse a browser request that names a person whose authority the service checks, on any
    action type (review finding 1). Presence is enough, null included: the BFF sends None itself."""
    for key in IDENTITY_PARAMS.values():
        if key in body.params:
            raise ApiError(422, "INVALID_REQUEST", field=f"params.{key}")


def _may_read(user: SessionUser, requester: object, approver: object) -> bool:
    """The creator of an action reads it, and an AP manager reads any. An approval has no
    requester, so its approver is the creator (review finding 6)."""
    if ADMIN_ROLE in user.roles:
        return True
    owner = requester if requester else approver
    return isinstance(owner, str) and owner == user.user_code


def _write_key(request: Request, user: SessionUser) -> str:
    """The Idempotency-Key of a triage or clock write. A key the browser sends is one user intent
    (a double-click or a retry after a 502 sends the same one), so the service gives the first
    answer to every repeat. It is namespaced by the person, so another person's key never matches
    this one. Without a key, each request gets a fresh id, as before."""
    supplied = request.headers.get("idempotency-key")
    if supplied is None:
        return f"wb-{uuid.uuid4().hex}"
    if CLIENT_KEY_PATTERN.fullmatch(supplied) is None:
        raise ApiError(422, "INVALID_REQUEST", field="Idempotency-Key")
    digest = hashlib.sha256(f"{user.user_code}\n{supplied}".encode()).hexdigest()
    return f"wb-{digest}"


def _webhook_body(conn: Any, action: str, body: ActionIn, actor: str) -> dict[str, Any]:
    target_type, doctype = ACTION_TARGET[action]
    given = dict(body.params)
    if body.exception_id is not None and "exception_id" in ACTION_PARAMS[action]:
        given.setdefault("exception_id", body.exception_id)
    # every documented key is sent (the service requires the keys), None when not given
    params = {key: given.get(key) for key in ACTION_PARAMS[action]}
    erp_name: str | None = None
    if doctype is not None:
        row = conn.execute(ERP_SQL, {"key": body.target_key, "type": doctype}).fetchone()
        erp_name = None if row is None else str(row[0])
    return {
        "action_type": action,
        "actor_id": actor,
        "target_key": body.target_key,
        "target_type": target_type,
        "erp_name": erp_name,
        "contract_version": 1,
        "params": params,
    }


def _check_triage(body: TriageIn) -> None:
    if body.op == "snooze":
        if body.until is None or body.until.tzinfo is None or body.until <= datetime.now(UTC):
            raise ApiError(422, "INVALID_REQUEST", field="until")
    elif body.until is not None:
        raise ApiError(422, "INVALID_REQUEST", field="until")
    if body.label is not None and body.op != "dismiss":
        raise ApiError(422, "INVALID_REQUEST", field="label")


def _passthrough(status: int, answer: dict[str, Any]) -> JSONResponse:
    if status in (200, 409):
        body = {key: answer.get(key) for key in TRIAGE_FIELDS}
        return JSONResponse(body, status_code=status)
    if status == 422:
        raise ApiError(422, "INVALID_REQUEST")
    raise ApiError(502, "ACTIONS_UNAVAILABLE")


def _call(fn: Any, *args: Any) -> tuple[int, dict[str, Any]]:
    try:
        status, answer = fn(*args)
    except ActionsUnavailable as exc:
        raise ApiError(502, "ACTIONS_UNAVAILABLE") from exc
    return status, answer
