"""Approve, edit or reject a proposed run (PHASE_7_PLAN D8, D14, G7.10).

This is the ONLY module that calls the action service (`POST {ACTIONS_URL}/actions/{ActionType}`,
bearer ACTIONS_TOKEN). The run path never imports it (tests/test_assistant_run.py and
test_assistant_review.py check that). A person decides; nothing here runs without a named person.

- approve: a static check and, for a projected target (an `ont.external_id` row), the live pre-check
  (`POST .../precheck`); then the webhook. Accepted (202) records APPROVED.
- edit: the same, with the person's text in place of the proposed text. The stored verdict carries
  the unified diff. Recorded as EDITED.
- reject: records REJECTED with the person's note. No call to the action service.
- A proposed NO_ACTION or DISMISS: approve records APPROVED with no action (nothing to submit).

A human intent is reserved durably before dispatch. A competing rejection cannot win afterward.
Only an accepted service receipt completes approval. An ambiguous outcome remains reserved and
only the same explicit human decision may retry the identical body/id after a lease expires.

`ai_run=<run id>` goes in the reason of HoldInvoice and the comment of ApprovePurchaseOrder (the
fields the service stores). OpenSupplierQuery has no reason field, so its link to the run is the
of_action_id `ai-<run id>` (recorded in ADR-22).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol, cast

import httpx

from ct_assistant.store import (
    DISPATCH_PENDING,
    DispatchIntent,
    DispatchRecord,
    RunRecord,
    RunStore,
    Verdict,
)

PERSON_PATTERN: Final = re.compile(r"[a-z][a-z0-9.]*")
REASON_CODE: Final = re.compile(r"[A-Z][A-Z0-9_]{0,60}")
CONTRACT_VERSION: Final = 1
TIMEOUT_S: Final = 10.0
INFORMATIONAL: Final = frozenset({"NO_ACTION", "DISMISS"})
# action type -> (target type in the service's route, whether the ERPNext name is required)
ROUTES: Final[Mapping[str, tuple[str, bool]]] = {
    "HoldInvoice": ("Invoice", True),
    "ApprovePurchaseOrder": ("PurchaseOrder", True),
    "OpenSupplierQuery": ("Supplier", False),
}
# The fields a person may edit, per action (the same as the model may propose, plus the draft).
EDITABLE: Final[Mapping[str, tuple[str, ...]]] = {
    "HoldInvoice": ("reason",),
    "ApprovePurchaseOrder": ("comment",),
    "OpenSupplierQuery": ("subject", "body"),
}

Verb = Literal["approve", "edit", "reject"]


class ActionsUnavailable(Exception):
    """The action service did not answer usefully. No detail is kept."""


class ErpNames(Protocol):
    """The ERPNext name of a projected object (ont.external_id), or None when not projected."""

    def name_for(self, object_key: str, external_type: str) -> str | None: ...


@dataclass(frozen=True)
class Decision:
    run_id: str
    person: str
    verdict: str
    edits: Mapping[str, str] | None = None
    note: str | None = None
    send: bool = False


@dataclass(frozen=True)
class Outcome:
    run_id: str
    status: str
    reason: str = ""
    of_action_id: str | None = None


def valid_person(person: str) -> bool:
    """The named person as the database keeps it (ops.assistant_feedback.person)."""
    return PERSON_PATTERN.fullmatch(person) is not None


def _wire_bytes(body: Mapping[str, Any]) -> bytes:
    """Immutable canonical UTF-8 JSON, used before and after PostgreSQL JSONB roundtrips."""
    return json.dumps(
        dict(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _wire_sha(body: Mapping[str, Any]) -> str:
    return hashlib.sha256(_wire_bytes(body)).hexdigest()


def _wire_error(record: DispatchRecord) -> str | None:
    if record.intent.wire_sha256 is None:
        return "DISPATCH_WIRE_UNVERIFIED"
    try:
        if record.intent.wire_sha256 != _wire_sha(record.intent.body):
            return "DISPATCH_WIRE_MISMATCH"
    except (ValueError, TypeError, UnicodeError):
        return "DISPATCH_WIRE_MISMATCH"
    return None


class ActionsClient:
    """The action service's HTTP contract. The token is kept private and never shown."""

    def __init__(
        self,
        base_url: str,
        token: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = TIMEOUT_S,
    ) -> None:
        self._token = token
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), transport=transport, timeout=timeout
        )

    def __repr__(self) -> str:
        return f"ActionsClient(base_url={str(self._http.base_url)!r})"

    def _post(self, path: str, body: Mapping[str, Any]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Idempotency-Key": str(body["of_action_id"]),
        }
        try:
            return self._http.post(path, content=_wire_bytes(body), headers=headers)
        except httpx.HTTPError as exc:
            raise ActionsUnavailable from exc

    def precheck(self, action_type: str, body: Mapping[str, Any]) -> tuple[bool, str]:
        reply = self._post(f"/actions/{action_type}/precheck", body)
        data = _json_object(reply)
        if reply.status_code != 200 or not isinstance(data.get("ok"), bool):
            raise ActionsUnavailable
        code = data.get("reason_code")
        return bool(data["ok"]), code if isinstance(code, str) and REASON_CODE.fullmatch(
            code
        ) else "PRECHECK_FAILED"

    def submit(self, action_type: str, body: Mapping[str, Any]) -> tuple[bool, str]:
        reply = self._post(f"/actions/{action_type}", body)
        data = _json_object(reply)
        if (
            data.get("status") == "accepted"
            and data.get("of_action_id") == body["of_action_id"]
            and (
                reply.status_code == 202
                or (reply.status_code == 200 and data.get("duplicate") is True)
            )
        ):
            return True, ""
        code = data.get("reason_code")
        if (
            reply.status_code in {400, 401, 403, 404, 409, 413, 415, 422}
            and data.get("status") == "refused"
            and isinstance(code, str)
            and REASON_CODE.fullmatch(code)
            and code != "ID_REUSED"
        ):
            return False, code
        raise ActionsUnavailable


def client_from_env(environ: Mapping[str, str] | None = None) -> ActionsClient:
    """The action service client from ACTIONS_URL and ACTIONS_TOKEN. Values are never printed."""
    env: Mapping[str, str] = os.environ if environ is None else environ
    url = env.get("ACTIONS_URL", "")
    token = env.get("ACTIONS_TOKEN", "")
    if not url or not token:
        raise RuntimeError("ACTIONS_URL and ACTIONS_TOKEN must be set to approve or edit an action")
    return ActionsClient(base_url=url, token=token)


def _json_object(reply: httpx.Response) -> dict[str, Any]:
    try:
        data = reply.json()
    except ValueError as exc:
        raise ActionsUnavailable from exc
    if not isinstance(data, dict):
        raise ActionsUnavailable
    return data


def _refused(run_id: str, code: str) -> Outcome:
    return Outcome(run_id=run_id, status="REFUSED", reason=code)


def _record(
    store: RunStore,
    run_id: str,
    status: str,
    verdict: Verb,
    *,
    diff: str | None,
    note: str | None,
    person: str,
    of_action_id: str | None,
) -> Outcome:
    if not store.decide(run_id, status, Verdict(run_id, person, verdict, diff, note)):
        return _refused(run_id, "RUN_NOT_PENDING")
    return Outcome(run_id=run_id, status=status, of_action_id=of_action_id)


def _proposal(run: RunRecord) -> tuple[str, str, dict[str, Any], dict[str, Any] | None]:
    output = run.output
    if not isinstance(output, dict):
        raise _Refusal("NO_PROPOSAL")
    action = output.get("proposed_action")
    if not isinstance(action, dict) or not isinstance(action.get("type"), str):
        raise _Refusal("NO_PROPOSAL")
    raw_params = action.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    draft = output.get("draft_email") if isinstance(output.get("draft_email"), dict) else None
    return str(action["type"]), str(action.get("target_key", "")), dict(params), draft


class _Refusal(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _suppliers_of_record(run: RunRecord) -> set[str]:
    found: set[str] = set()
    for item in run.input.get("tool_results", []):
        if not isinstance(item, dict):
            continue
        result = item.get("result")
        if not isinstance(result, dict):
            continue
        if isinstance(result.get("supplier_key"), str):
            found.add(result["supplier_key"])
        if item.get("name") == "get_supplier" and isinstance(result.get("key"), str):
            found.add(result["key"])
    return found


def _texts(
    action: str, params: Mapping[str, Any], draft: Mapping[str, Any] | None
) -> dict[str, str]:
    if action == "OpenSupplierQuery":
        if draft is None:
            raise _Refusal("NO_DRAFT")
        return {"subject": str(draft.get("subject", "")), "body": str(draft.get("body", ""))}
    field = EDITABLE[action][0]
    return {field: str(params.get(field) or "")}


def _diff(proposed: Mapping[str, str], edited: Mapping[str, str]) -> str:
    lines: list[str] = []
    for name in edited:
        before = proposed.get(name, "").splitlines()
        after = edited[name].splitlines()
        if before == after:
            continue
        lines.extend(
            difflib.unified_diff(
                before, after, fromfile=f"proposed.{name}", tofile=f"edited.{name}", lineterm=""
            )
        )
    return "\n".join(lines)


def _body(
    run: RunRecord,
    decision: Decision,
    action: str,
    subject_key: str,
    texts: Mapping[str, str],
    erp_names: ErpNames,
) -> tuple[dict[str, Any], str | None]:
    """The webhook body for the action, and the ERPNext name it targets (None for a supplier)."""
    target_type, needs_name = ROUTES[action]
    of_action_id = f"ai-{run.run_id}"
    if action == "OpenSupplierQuery":
        draft = run.output.get("draft_email") if isinstance(run.output, dict) else None
        supplier = str(draft.get("to_supplier_key", "")) if isinstance(draft, dict) else ""
        if supplier not in _suppliers_of_record(run):
            raise _Refusal("SUPPLIER_MISMATCH")
        params: dict[str, Any] = {
            "subject": texts["subject"],
            "body": texts["body"],
            "draft_approved_by": decision.person,
        }
        if decision.send:
            params["confirmSend"] = True
        return _envelope(
            of_action_id, action, decision.person, target_type, supplier, None, params
        ), None
    erp_name = erp_names.name_for(subject_key, target_type)
    if needs_name and erp_name is None:
        raise _Refusal("NOT_PROJECTED")
    if action == "HoldInvoice":
        params = {
            "reason": f"{texts['reason']} ai_run={run.run_id}",
            "exception_id": run.exception_id,
        }
    else:
        params = {"comment": f"{texts['comment']} ai_run={run.run_id}"}
    body = _envelope(
        of_action_id, action, decision.person, target_type, subject_key, erp_name, params
    )
    return body, erp_name


def _envelope(
    of_action_id: str,
    action: str,
    person: str,
    target_type: str,
    target_key: str,
    erp_name: str | None,
    params: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "of_action_id": of_action_id,
        "action_type": action,
        "actor_id": person,
        "target_type": target_type,
        "target_key": target_key,
        "erp_name": erp_name,
        "contract_version": CONTRACT_VERSION,
        "params": dict(params),
    }


def _check_edits(decision: Decision, action: str, proposed: Mapping[str, str]) -> dict[str, str]:
    """The fields the person changed. Nothing else may change, and no field may end up blank."""
    edits = dict(decision.edits or {})
    if not edits:
        raise _Refusal("NO_CHANGE")
    if set(edits) - set(EDITABLE[action]):
        raise _Refusal("EDIT_NOT_ALLOWED")
    if any(not value.strip() for value in edits.values()):
        raise _Refusal("EMPTY_TEXT")
    changed = {name: value for name, value in edits.items() if value != proposed.get(name)}
    if not changed:
        raise _Refusal("NO_CHANGE")
    return changed


def _decision_signature(decision: Decision) -> str:
    """Bind an explicit human retry to the original actor, edits, and send choice."""
    body = {
        "run_id": decision.run_id,
        "person": decision.person,
        "verdict": decision.verdict,
        "edits": dict(decision.edits or {}),
        "note": decision.note,
        "send": decision.send,
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _dispatch_reserved(store: RunStore, actions: ActionsClient, record: DispatchRecord) -> Outcome:
    """Only immutable reserved intent goes over the wire; retry is never automatic."""
    run_id = record.intent.verdict.run_id
    body = record.intent.body
    action_id = str(body["of_action_id"])
    if error := _wire_error(record):
        return Outcome(run_id, DISPATCH_PENDING, error, action_id)
    try:
        accepted, code = actions.submit(str(body["action_type"]), body)
    except ActionsUnavailable:
        status = store.settle(run_id, record.attempt, "UNCERTAIN", "ACTIONS_UNAVAILABLE")
        return Outcome(run_id, status, "ACTIONS_UNAVAILABLE", action_id)
    status = store.settle(run_id, record.attempt, "ACCEPTED" if accepted else "REFUSED", code)
    return Outcome(run_id, status, code, action_id)


def decide(
    decision: Decision,
    *,
    store: RunStore,
    actions: ActionsClient,
    erp_names: ErpNames,
) -> Outcome:
    """Apply one person's decision to one run. Returns the outcome; never raises for a refusal."""
    run_id = decision.run_id
    if not valid_person(decision.person):
        return _refused(run_id, "PERSON_INVALID")
    if decision.verdict not in ("approve", "edit", "reject"):
        return _refused(run_id, "VERDICT_INVALID")
    run = store.get(run_id)
    if run is None:
        return _refused(run_id, "RUN_NOT_FOUND")
    if run.status == DISPATCH_PENDING:
        record = store.dispatch(run_id)
        if record is None:
            return _refused(run_id, "DISPATCH_INTENT_MISSING")
        signature = _decision_signature(decision)
        if signature != record.intent.signature:
            return _refused(run_id, "DISPATCH_RESERVED")
        if error := _wire_error(record):
            return Outcome(run_id, DISPATCH_PENDING, error, str(record.intent.body["of_action_id"]))
        claimed = store.retry(run_id, signature)
        if claimed is None:
            return Outcome(
                run_id,
                DISPATCH_PENDING,
                "DISPATCH_IN_PROGRESS",
                str(record.intent.body["of_action_id"]),
            )
        return _dispatch_reserved(store, actions, claimed)
    if run.status != "PROPOSED":
        return _refused(run_id, "RUN_NOT_PENDING")
    verdict = cast(Verb, decision.verdict)
    if verdict == "reject":
        note = (decision.note or "").strip()
        if not note:
            return _refused(run_id, "NOTE_REQUIRED")
        return _record(
            store,
            run_id,
            "REJECTED",
            "reject",
            diff=None,
            note=note,
            person=decision.person,
            of_action_id=None,
        )
    try:
        action, subject_key, params, draft = _proposal(run)
        if action in INFORMATIONAL:
            if verdict == "edit":
                raise _Refusal("EDIT_NOT_ALLOWED")
            return _record(
                store,
                run_id,
                "APPROVED",
                "approve",
                diff=None,
                note=None,
                person=decision.person,
                of_action_id=None,
            )
        if action not in ROUTES:
            raise _Refusal("ACTION_NOT_SUBMITTABLE")
        proposed = _texts(action, params, draft)
        diff: str | None = None
        texts = dict(proposed)
        if verdict == "edit":
            changed = _check_edits(decision, action, proposed)
            diff = _diff(proposed, changed)
            texts.update(changed)
        if any(not value.strip() for value in texts.values()):
            raise _Refusal("EMPTY_TEXT")
        body, erp_name = _body(run, decision, action, subject_key, texts, erp_names)
        if erp_name is not None:
            allowed, code = actions.precheck(action, body)
            if not allowed:
                raise _Refusal(code)

    except _Refusal as refusal:
        return _refused(run_id, refusal.code)
    except ActionsUnavailable:
        return _refused(run_id, "ACTIONS_UNAVAILABLE")
    intent = DispatchIntent(
        Verdict(run_id, decision.person, verdict, diff, None),
        _decision_signature(decision),
        body,
        _wire_sha(body),
    )
    record = store.reserve(intent)
    if record is None:
        return _refused(run_id, "RUN_NOT_PENDING")
    return _dispatch_reserved(store, actions, record)
