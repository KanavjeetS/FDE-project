"""HTTP ingress of the action service (PHASE_5_PLAN A11, A12; docs/API.md "Action webhook").

open-foundry posts one webhook per action to `POST /actions/{ActionType}` (contract version 1), and
the undo of an executed action to `POST /actions/undo`. This module only authenticates the caller
(the bearer, compared in constant time), checks the shape of the request, maps its fields to
`service.request` and `service.undo`, and turns the outcome into the HTTP answer. Every authority,
pre-check and lock decision stays in the service, and the ERPNext-side guard stays in ct_hooks.

Responses and log lines carry fixed reason codes and ids only: no exception text, SQL, ERPNext body,
header value, key or token (A12). An unexpected failure answers a generic 500 with a correlation id.

Idempotency (docs/API.md 200 and 409 rows) is durable: an accepted `of_action_id` and the sha256 of
its body are stored in `ops.webhook_request` in the same transaction as the action and its outbox
row. A transaction-scoped advisory lock on the id serialises the check, the request and the insert,
so two identical retries cannot both create an action. A retry is answered as a duplicate with the
stored action id; a reused id with another body is ID_REUSED.

Trust in the identity params (review finding 1): `actor_id`, `approver` and the person named in
`params` (`second_approver_id`, `approver_id`, `draft_approved_by`) are trusted only because the
caller holds the bearer. Only server-side callers (the BFF, the assistant, the tests) may send
them; the BFF never forwards a browser value for these (it refuses the request, 422, and sends
None itself). The service checks each named person against ops.action_authority, so a server-side
caller can still name a person, but cannot make the check pass for one who lacks the authority.

Triage and clock writes take an optional `Idempotency-Key` (the BFF sends `wb-<uuid4>`). The key
and the canonical body's sha256 are stored in `ops.webhook_request`; a retry with the same body gets
the first answer, the same key with another body is 409 ID_REUSED (ops_actions docstring).

TODO (deferred, PHASE_5_PLAN C4): the supplier key (`target_key`) and the material key of a raise
are not mapped to ERPNext names here. Until that mapping lands, RaisePurchaseOrder and
OpenSupplierQuery fail closed: the pre-check refuses them with a fixed code.

Run: `python -m ct_actions.api` (uvicorn on 0.0.0.0:8099, real settings, ERPNext client from env).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

import psycopg
import uvicorn
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from ct_actions import ops_actions, precheck, service
from ct_actions.authority import ActionType
from ct_actions.config import Settings, require_value
from ct_actions.ports import ErpPort
from ct_actions.service import ERP_UNAVAILABLE, ActionStateError, Registry
from ct_actions.states import State

Connection = psycopg.Connection[tuple[object, ...]]
ConnFactory = Callable[[], Connection]

log = logging.getLogger("ct_actions.api")

CONTRACT_VERSION: Final = 1
MAX_BODY_BYTES: Final = 64 * 1024
HOST: Final = "0.0.0.0"  # noqa: S104 (the container's published port; the bearer guards it)
PORT: Final = 8099
JSON_MEDIA: Final = "application/json"
ID_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
UNDO_ID_PATTERN: Final = re.compile(r"act\.ct\.[A-Za-z0-9._@-]+")
MAX_UNDO_ID_LENGTH: Final = 200
_PRECHECK_ID: Final = "precheck"  # stands in for an absent of_action_id; never stored


@dataclass(frozen=True)
class _Route:
    """What one `{ActionType}` path accepts: the target type, whether `erp_name` is required, and
    the params with their kind (`text`: str or null; `text!`: non-blank str; `number`; `bool`)."""

    action_type: ActionType
    target_type: str
    erp_name_required: bool
    params: Mapping[str, str]


_ROUTES: Final[Mapping[str, _Route]] = {
    "HoldInvoice": _Route(
        ActionType.HOLD_INVOICE,
        "Invoice",
        True,
        {"reason": "text", "exception_id": "text"},
    ),
    "ReleaseInvoice": _Route(
        ActionType.RELEASE_INVOICE,
        "Invoice",
        True,
        {"override_reason": "text", "exceptions_resolved": "bool", "second_approver_id": "text"},
    ),
    "RaisePurchaseOrder": _Route(
        ActionType.RAISE_PO,
        "Supplier",
        False,
        {
            "material_key": "text",
            "quantity": "number",
            "unit_price_eur": "number",
            "approver_id": "text!",
            "requisition_key": "text",
        },
    ),
    "ApprovePurchaseOrder": _Route(
        ActionType.APPROVE_PO,
        "PurchaseOrder",
        True,
        {"comment": "text"},
    ),
    "OpenSupplierQuery": _Route(
        ActionType.SUPPLIER_QUERY,
        "Supplier",
        False,
        # confirmSend is the explicit yes a sent email needs; "bool?" is optional (null or absent)
        {"subject": "text", "body": "text", "draft_approved_by": "text", "confirmSend": "bool?"},
    ),
}


@dataclass(frozen=True)
class _Submission:
    """A webhook body that passed the checks, mapped to the arguments of `service.request`."""

    of_action_id: str
    action_type: ActionType
    requester: str
    approver: str | None
    target: str
    params: dict[str, Any]
    reason: str | None
    exception_id: str | None
    digest: str
    confirmed: bool = False  # the caller's explicit yes (params.confirmSend), for a supplier query


def create_app(
    settings: Settings,
    *,
    conn_factory: ConnFactory,
    erp: ErpPort,
    registry: Registry,
    org_id: str,
) -> FastAPI:
    """The ingress. Refuses to build without a bearer token or an organisation, so it never runs
    open. `conn_factory` opens one connection per request; the app closes it."""
    token = require_value(settings.actions_token, "ACTIONS_TOKEN")
    org = require_value(org_id, "CT_ORG_IDS")
    app = FastAPI(title="ct-actions", docs_url=None, redoc_url=None, openapi_url=None)

    def settle_submission(conn: Connection, sub: _Submission) -> JSONResponse:
        """The check, the request and the ledger row, in the caller's transaction."""
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_lock_key(sub.of_action_id),))
        stored = _stored(conn, sub.of_action_id)
        if stored is not None:
            return _replay(stored, sub)
        outcome = service.request(
            conn,
            erp,
            registry,
            sub.action_type.value,
            sub.requester,
            sub.approver,
            sub.target,
            sub.params,
            sub.reason,
            sub.exception_id,
            org_id=org,
            confirmed=sub.confirmed,
        )
        if outcome.state is State.ACCEPTED:
            conflict = _remember(conn, sub, outcome.action_id)
            if conflict is not None:  # cannot happen under the advisory lock; answered, not hidden
                log.error("webhook ledger row already present for a locked key")
                return _replay(conflict, sub)
            return JSONResponse(
                status_code=202,
                content={
                    "status": "accepted",
                    "of_action_id": sub.of_action_id,
                    "duplicate": False,
                },
            )
        if outcome.state is not State.REFUSED:
            raise RuntimeError("the service answered an unexpected state")
        return _business_refusal(outcome.reason)

    def submit(sub: _Submission) -> JSONResponse:
        conn: Connection | None = None
        try:
            conn = conn_factory()
            with conn.transaction():
                return settle_submission(conn, sub)
        except Exception as exc:
            return _internal(exc)
        finally:
            if conn is not None:
                conn.close()

    def undo(action_id: str, actor: str) -> JSONResponse:
        try:
            conn = conn_factory()
            try:
                outcome = service.undo(conn, erp, registry, action_id, actor)
            finally:
                conn.close()
        except LookupError:
            return _refusal(404, "ACTION_NOT_FOUND")
        except ActionStateError:
            return _refusal(409, "ACTION_NOT_UNDOABLE")
        except Exception as exc:
            return _internal(exc)
        if outcome.state is State.ACCEPTED:
            return JSONResponse(
                status_code=202,
                content={
                    "status": "accepted",
                    "action_id": outcome.action_id,
                    "state": outcome.state.value,
                    "reason_code": outcome.reason,
                    "audit_id": None,
                },
            )
        status = 503 if outcome.reason == ERP_UNAVAILABLE else 409
        return JSONResponse(
            status_code=status,
            content={
                "status": "error" if status == 503 else "refused",
                "action_id": outcome.action_id,
                "state": outcome.state.value,
                "reason_code": outcome.reason,
                "audit_id": outcome.audit_id,
            },
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/actions/undo")
    async def undo_action(request: Request) -> JSONResponse:
        if not _bearer_ok(request, token):
            return _refusal(401, "UNAUTHENTICATED")
        if _media_type(request) != JSON_MEDIA:
            return _refusal(415, "UNSUPPORTED_MEDIA_TYPE")
        raw = await _read_capped(request)
        if raw is None:
            return _refusal(413, "PAYLOAD_TOO_LARGE")
        payload = _parse_object(raw)
        if payload is None:
            return _invalid("body")
        action_id = payload.get("action_id")
        if not isinstance(action_id, str) or not _undo_id_ok(action_id):
            return _invalid("action_id")
        actor = payload.get("actor")
        if not _non_blank(actor):
            return _invalid("actor")
        return await run_in_threadpool(undo, action_id, str(actor))

    @app.post("/actions/{action_type}")
    async def submit_action(action_type: str, request: Request) -> JSONResponse:
        if not _bearer_ok(request, token):
            return _refusal(401, "UNAUTHENTICATED")
        route = _ROUTES.get(action_type)
        if route is None:
            return _refusal(404, "UNKNOWN_ACTION_TYPE")
        if _media_type(request) != JSON_MEDIA:
            return _refusal(415, "UNSUPPORTED_MEDIA_TYPE")
        raw = await _read_capped(request)
        if raw is None:
            return _refusal(413, "PAYLOAD_TOO_LARGE")
        payload = _parse_object(raw)
        if payload is None:
            return _invalid("body")
        checked = _check(
            payload,
            action_type,
            route,
            request.headers.get("idempotency-key"),
            hashlib.sha256(raw).hexdigest(),
        )
        if isinstance(checked, str):
            return _invalid(checked)
        return await run_in_threadpool(submit, checked)

    def run_triage(
        req: ops_actions.TriageRequest, idem: ops_actions.Idempotency | None
    ) -> JSONResponse:
        conn: Connection | None = None
        try:
            conn = conn_factory()
            outcome = ops_actions.triage(conn, req, org_id=org, idempotency=idem)
        except ops_actions.IdempotencyConflict:
            return _refusal(409, "ID_REUSED")
        except LookupError:
            return _refusal(404, "EXCEPTION_NOT_FOUND")
        except Exception as exc:
            return _internal(exc)
        finally:
            if conn is not None:
                conn.close()
        return _ops_answer(outcome)

    def run_clock(
        req: ops_actions.ClockRequest, idem: ops_actions.Idempotency | None
    ) -> JSONResponse:
        conn: Connection | None = None
        try:
            conn = conn_factory()
            outcome = ops_actions.clock(
                conn,
                req,
                org_id=org,
                admins=ops_actions.clock_admins(os.environ),
                idempotency=idem,
            )
        except ops_actions.IdempotencyConflict:
            return _refusal(409, "ID_REUSED")
        except Exception as exc:
            return _internal(exc)
        finally:
            if conn is not None:
                conn.close()
        return _ops_answer(outcome)

    def run_precheck(sub: _Submission) -> JSONResponse:
        conn: Connection | None = None
        try:
            conn = conn_factory()
            result = precheck.check(
                conn,
                erp,
                registry,
                sub.action_type,
                requester=sub.requester,
                approver=sub.approver,
                target=sub.target,
                params=sub.params,
                reason=sub.reason,
                action_id=sub.of_action_id,
                confirmed=sub.confirmed,
            )
        except Exception as exc:
            return _internal(exc)
        finally:
            if conn is not None:
                conn.close()
        return JSONResponse(
            status_code=200,
            content={"ok": result.ok, "reason_code": result.reason_code, "message": result.message},
        )

    @app.post("/triage")
    async def triage_action(request: Request) -> JSONResponse:
        if not _bearer_ok(request, token):
            return _refusal(401, "UNAUTHENTICATED")
        payload = await _read_object(request)
        if isinstance(payload, JSONResponse):
            return payload
        try:
            req = ops_actions.parse_triage(payload, now=datetime.now(UTC))
        except ops_actions.InvalidRequest as exc:
            return _invalid(exc.field)
        idem = _idempotency(request, payload)
        if isinstance(idem, JSONResponse):
            return idem
        return await run_in_threadpool(run_triage, req, idem)

    @app.post("/clock")
    async def clock_action(request: Request) -> JSONResponse:
        if not _bearer_ok(request, token):
            return _refusal(401, "UNAUTHENTICATED")
        payload = await _read_object(request)
        if isinstance(payload, JSONResponse):
            return payload
        try:
            req = ops_actions.parse_clock(payload)
        except ops_actions.InvalidRequest as exc:
            return _invalid(exc.field)
        idem = _idempotency(request, payload)
        if isinstance(idem, JSONResponse):
            return idem
        return await run_in_threadpool(run_clock, req, idem)

    @app.post("/actions/{action_type}/precheck")
    async def precheck_action(action_type: str, request: Request) -> JSONResponse:
        if not _bearer_ok(request, token):
            return _refusal(401, "UNAUTHENTICATED")
        route = _ROUTES.get(action_type)
        if route is None:
            return _refusal(404, "UNKNOWN_ACTION_TYPE")
        payload = await _read_object(request)
        if isinstance(payload, JSONResponse):
            return payload
        probe = dict(payload)
        if "of_action_id" not in probe:  # optional for a pre-check; the id is never stored
            probe["of_action_id"] = _PRECHECK_ID
        checked = _check(probe, action_type, route, probe.get("of_action_id"), "")
        if isinstance(checked, str):
            return _invalid(checked)
        return await run_in_threadpool(run_precheck, checked)

    return app


def _check(
    payload: Mapping[str, Any],
    name: str,
    route: _Route,
    header_key: str | None,
    digest: str,
) -> _Submission | str:
    """The first field that breaks docs/API.md, or the mapped submission. Same order as the mock."""
    of_action_id = payload.get("of_action_id")
    if not isinstance(of_action_id, str) or ID_PATTERN.fullmatch(of_action_id) is None:
        return "of_action_id"
    if payload.get("action_type") != name:
        return "action_type"
    if not _non_blank(payload.get("actor_id")):
        return "actor_id"
    if not _non_blank(payload.get("target_key")):
        return "target_key"
    version = payload.get("contract_version")
    if type(version) is not int or version != CONTRACT_VERSION:
        return "contract_version"
    if header_key != of_action_id:
        return "Idempotency-Key"
    if payload.get("target_type") != route.target_type:
        return "target_type"
    erp_name = payload.get("erp_name")
    if route.erp_name_required:
        if not _non_blank(erp_name):
            return "erp_name"
    elif erp_name is not None:
        return "erp_name"
    params = payload.get("params")
    if not isinstance(params, dict):
        return "params"
    values: dict[str, Any] = {}
    for key, kind in route.params.items():
        optional = kind.endswith("?")
        if key not in params:
            if optional:
                values[key] = None
                continue
            return f"params.{key}"
        if not _valid_param(params[key], kind.rstrip("?")):
            return f"params.{key}"
        values[key] = params[key]
    return _submission(
        route,
        of_action_id,
        str(payload["actor_id"]),
        str(payload["target_key"]),
        _text(erp_name),
        values,
        digest,
    )


def _submission(
    route: _Route,
    of_action_id: str,
    actor: str,
    target_key: str,
    erp_name: str | None,
    values: Mapping[str, Any],
    digest: str,
) -> _Submission:
    """The documented fields of one action, as `service.request` takes them. The service reads
    the person from `requester` (and `approver` for release and approval), so the actor fills the
    role the action needs. Invoices and POs are targeted by their ERPNext name; suppliers by the
    supplier key, which is all the contract gives."""
    kind = route.action_type
    if kind is ActionType.HOLD_INVOICE:
        return _Submission(
            of_action_id,
            kind,
            requester=actor,
            approver=None,
            target=erp_name or "",
            params=dict(values),
            reason=_text(values["reason"]),
            exception_id=_text(values["exception_id"]),
            digest=digest,
        )
    if kind is ActionType.RELEASE_INVOICE:
        # The releasing manager is the actor (as in service.undo). The service reads the second
        # approver under the name "second_approver".
        return _Submission(
            of_action_id,
            kind,
            requester=actor,
            approver=actor,
            target=erp_name or "",
            params={
                "override_reason": values["override_reason"],
                "exceptions_resolved": values["exceptions_resolved"],
                "second_approver": values["second_approver_id"],
            },
            reason=_text(values["override_reason"]),
            exception_id=None,
            digest=digest,
        )
    if kind is ActionType.RAISE_PO:
        return _Submission(
            of_action_id,
            kind,
            requester=actor,
            approver=_text(values["approver_id"]),
            target=target_key,
            params=dict(values),
            reason=None,
            exception_id=None,
            digest=digest,
        )
    if kind is ActionType.SUPPLIER_QUERY:
        # The draft approver is the person the service checks (the approver); a sent email needs the
        # explicit yes of params.confirmSend. The supplier key is deferred (see the module
        # docstring).
        return _Submission(
            of_action_id,
            kind,
            requester=actor,
            approver=_text(values["draft_approved_by"]),
            target=target_key,
            params=dict(values),
            reason=None,
            exception_id=None,
            digest=digest,
            confirmed=values.get("confirmSend") is True,
        )
    if kind is ActionType.APPROVE_PO:
        # The contract has no requester for an approval. An empty one is refused by the service
        # (REQUESTER_MISSING), so segregation of duties fails closed.
        return _Submission(
            of_action_id,
            kind,
            requester="",
            approver=actor,
            target=erp_name or "",
            params=dict(values),
            reason=_text(values["comment"]),
            exception_id=None,
            digest=digest,
        )
    return _Submission(
        of_action_id,
        kind,
        requester=actor,
        approver=None,
        target=target_key,
        params=dict(values),
        reason=None,
        exception_id=None,
        digest=digest,
    )


def _bearer_ok(request: Request, token: str) -> bool:
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    return scheme == "Bearer" and hmac.compare_digest(
        supplied.encode("utf-8"), token.encode("utf-8")
    )


def _media_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


async def _read_object(request: Request) -> dict[str, Any] | JSONResponse:
    """The JSON object of a body, or the refusal: 415, 413, or 422 naming `body`. The bearer is
    checked by the caller."""
    if _media_type(request) != JSON_MEDIA:
        return _refusal(415, "UNSUPPORTED_MEDIA_TYPE")
    raw = await _read_capped(request)
    if raw is None:
        return _refusal(413, "PAYLOAD_TOO_LARGE")
    payload = _parse_object(raw)
    if payload is None:
        return _invalid("body")
    return payload


def _idempotency(
    request: Request, payload: Mapping[str, Any]
) -> ops_actions.Idempotency | JSONResponse | None:
    """The optional `Idempotency-Key` of a triage or clock write. Its body is the canonical JSON of
    the request, so a retry with the same fields matches whatever its spacing."""
    key = request.headers.get("idempotency-key")
    if key is None:
        return None
    if ID_PATTERN.fullmatch(key) is None:
        return _invalid("Idempotency-Key")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return ops_actions.Idempotency(key, hashlib.sha256(canonical.encode("utf-8")).hexdigest())


def _ops_answer(outcome: ops_actions.WriteOutcome) -> JSONResponse:
    """An EXECUTED triage or clock write is 200; a REFUSED one is 409, with reason and audit id."""
    content = {
        "action_id": outcome.action_id,
        "state": outcome.state.value,
        "reason_code": outcome.reason,
        "audit_id": outcome.audit_id,
    }
    if outcome.state is State.EXECUTED:
        return JSONResponse(status_code=200, content={"status": "executed", **content})
    return JSONResponse(status_code=409, content={"status": "refused", **content})


async def _read_capped(request: Request) -> bytes | None:
    """The body, or None when it is over the 64 KB limit (read no further than the limit)."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _reject_constant(name: str) -> Any:
    raise ValueError("a non-finite number is not allowed")


def _parse_object(raw: bytes) -> dict[str, Any] | None:
    try:
        parsed: object = json.loads(raw, parse_constant=_reject_constant)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _non_blank(value: object) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _valid_param(value: object, kind: str) -> bool:
    if kind == "text!":
        return _non_blank(value)
    if kind == "text":
        return value is None or isinstance(value, str)
    if kind == "bool":
        return value is None or isinstance(value, bool)
    return value is None or (isinstance(value, int | float) and not isinstance(value, bool))


def _undo_id_ok(value: str) -> bool:
    return len(value) <= MAX_UNDO_ID_LENGTH and UNDO_ID_PATTERN.fullmatch(value) is not None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _lock_key(of_action_id: str) -> int:
    """A signed 64-bit key for pg_advisory_xact_lock, from the id (a fixed hash)."""
    digest = hashlib.sha256(of_action_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _stored(conn: Connection, of_action_id: str) -> tuple[str, str] | None:
    """The stored (body digest, action id) of an accepted id, or None."""
    row = conn.execute(
        "SELECT body_sha256, action_id FROM ops.webhook_request WHERE of_action_id = %s",
        (of_action_id,),
    ).fetchone()
    if row is None:
        return None
    return str(row[0]), str(row[1])


def _remember(conn: Connection, sub: _Submission, action_id: str) -> tuple[str, str] | None:
    """Store an accepted id. ON CONFLICT DO NOTHING, then the stored row is read back: a row that
    was there first is returned, and None means this request stored it."""
    row = conn.execute(
        "INSERT INTO ops.webhook_request (of_action_id, body_sha256, action_id)"
        " VALUES (%s, %s, %s) ON CONFLICT (of_action_id) DO NOTHING RETURNING of_action_id",
        (sub.of_action_id, sub.digest, action_id),
    ).fetchone()
    if row is not None:
        return None
    return _stored(conn, sub.of_action_id)


def _replay(stored: tuple[str, str], sub: _Submission) -> JSONResponse:
    """A retry of an accepted id: the same body is a duplicate with the stored action id, another
    body is ID_REUSED (docs/API.md)."""
    digest, action_id = stored
    if hmac.compare_digest(digest, sub.digest):
        return JSONResponse(
            status_code=200,
            content={
                "status": "accepted",
                "of_action_id": sub.of_action_id,
                "action_id": action_id,
                "duplicate": True,
            },
        )
    return _refusal(409, "ID_REUSED")


def _refusal(status: int, reason_code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"status": "refused", "reason_code": reason_code}
    )


def _invalid(field: str) -> JSONResponse:
    """422 names the field only, never its value."""
    return JSONResponse(
        status_code=422,
        content={"status": "refused", "reason_code": "INVALID_REQUEST", "field": field},
    )


def _business_refusal(reason: str) -> JSONResponse:
    """A REFUSED outcome: 409 with the reason code (docs/API.md). An ERPNext outage is transient,
    so it is a 503 that open-foundry retries."""
    if reason == ERP_UNAVAILABLE:
        return JSONResponse(
            status_code=503, content={"status": "error", "reason_code": ERP_UNAVAILABLE}
        )
    return _refusal(409, reason)


def _internal(exc: Exception) -> JSONResponse:
    """A generic 500. The log has the correlation id and the exception class, never its text."""
    correlation_id = uuid.uuid4().hex
    log.error("request failed correlation_id=%s error=%s", correlation_id, type(exc).__name__)
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "reason_code": "INTERNAL_ERROR",
            "correlation_id": correlation_id,
        },
    )


def _first_org(raw: str) -> str:
    """The organisation the actions are written for: the first CT_ORG_IDS entry (.env.example)."""
    ids = [part.strip() for part in raw.split(",") if part.strip()]
    return require_value(ids[0] if ids else "", "CT_ORG_IDS")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    org_id = _first_org(os.environ.get("CT_ORG_IDS", ""))
    from ct_actions.catalogue import REGISTRY
    from ct_actions.db import connect_actions
    from ct_actions.erp import ErpClient

    with ErpClient(settings.erp_url, settings.erp_key, settings.erp_secret) as erp:
        app = create_app(
            settings,
            conn_factory=lambda: connect_actions(settings),
            erp=erp,
            registry=REGISTRY,
            org_id=org_id,
        )
        uvicorn.run(app, host=HOST, port=PORT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
