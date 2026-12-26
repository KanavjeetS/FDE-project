"""Approve, edit and reject of a run (PHASE_7_PLAN D14, G7.10), with the action service mocked by
httpx.MockTransport. Offline: no network, no database.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import pytest

from ct_assistant import review as review_mod
from ct_assistant.review import (
    ActionsClient,
    Decision,
    Outcome,
    decide,
    valid_person,
)
from ct_assistant.store import MemoryRunStore, RunRecord

PKG = Path(review_mod.__file__).resolve().parent
RUN_ID = "ar-0123456789abcdef01234567"
TOKEN = "unit-test-token-not-real"  # noqa: S105 - test double, not a secret
ACTIONS_URL = "http://actions.test"
INVOICE_KEY = "inv.bpi.1001"
PO_KEY = "po.bpi.4507013184"
SUPPLIER = "sup.bpi.vendorID_0555"


class Erp:
    def __init__(self, names: dict[str, str] | None = None) -> None:
        self.names = (
            names if names is not None else {INVOICE_KEY: "ACC-PINV-2026-0001", PO_KEY: "PO-0001"}
        )

    def name_for(self, object_key: str, external_type: str) -> str | None:
        return self.names.get(object_key)


def _output(
    action: str,
    params: dict[str, Any] | None = None,
    draft: dict[str, Any] | None = None,
    target: str = INVOICE_KEY,
) -> dict[str, Any]:
    return {
        "facts": [],
        "diagnosis": "The invoice exceeds the receipt.",
        "proposed_action": {"type": action, "target_key": target, "params": params or {}},
        "draft_email": draft,
        "missing_information": [],
        "confidence": "HIGH",
        "cited_fact_ids": [],
    }


def _run(status: str = "PROPOSED", action: str = "HoldInvoice", **overrides: Any) -> RunRecord:
    if action == "HoldInvoice":
        params: dict[str, Any] = {"reason": "Invoice is above the receipt value."}
        target = INVOICE_KEY
        draft = None
    elif action == "ApprovePurchaseOrder":
        params = {"comment": "Within tolerance."}
        target = PO_KEY
        draft = None
    elif action == "OpenSupplierQuery":
        params = {}
        target = SUPPLIER
        draft = {
            "to_supplier_key": SUPPLIER,
            "subject": "Query on order",
            "body": "Please confirm the quantity.",
        }
    else:
        params, target, draft = {}, INVOICE_KEY, None
    data: dict[str, Any] = {
        "run_id": RUN_ID,
        "exception_id": "exc.r1.inv.bpi.1001",
        "case_ref": None,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "prompt_sha256": "c" * 64,
        "input": {
            "request": {"rule_id": "R1", "subject_key": INVOICE_KEY},
            "tool_calls": [],
            "tool_results": [
                {"name": "get_supplier", "result": {"key": SUPPLIER, "supplier_key": SUPPLIER}}
            ],
        },
        "output": _output(action, params, draft, target),
        "validation": {"ok": True},
        "status": status,
        "tokens_in": 100,
        "tokens_out": 20,
        "cost_usd": 0,
        "latency_ms": 10,
    }
    data.update(overrides)
    data["cost_usd"] = Decimal(str(data["cost_usd"]))
    return RunRecord(**data)


class Actions:
    """A scripted action service: a handler per path, and a log of every request."""

    def __init__(
        self,
        *,
        precheck: Callable[[], httpx.Response] | None = None,
        submit: Callable[[], httpx.Response] | None = None,
        raises: bool = False,
    ) -> None:
        self.precheck_reply = precheck or (
            lambda: httpx.Response(200, json={"ok": True, "reason_code": "OK", "message": ""})
        )
        self.submit_reply = submit or (
            lambda: httpx.Response(
                202, json={"status": "accepted", "of_action_id": f"ai-{RUN_ID}", "duplicate": False}
            )
        )
        self.raises = raises
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raises:
            raise httpx.ConnectError("refused")
        if request.url.path.endswith("/precheck"):
            return self.precheck_reply()
        return self.submit_reply()

    def client(self) -> ActionsClient:
        return ActionsClient(
            base_url=ACTIONS_URL,
            token=TOKEN,
            transport=httpx.MockTransport(self.handler),
        )

    def submits(self) -> list[httpx.Request]:
        return [r for r in self.requests if not r.url.path.endswith("/precheck")]

    def body(self, index: int = 0) -> dict[str, Any]:
        return json.loads(self.submits()[index].content)


def _store(run: RunRecord | None = None) -> MemoryRunStore:
    store = MemoryRunStore()
    store.save(run or _run())
    return store


def _decision(**overrides: Any) -> Decision:
    data: dict[str, Any] = {"run_id": RUN_ID, "person": "analyst.one", "verdict": "approve"}
    data.update(overrides)
    return Decision(**data)


def _go(
    store: MemoryRunStore, actions: Actions, decision: Decision, erp: Erp | None = None
) -> Outcome:
    return decide(decision, store=store, actions=actions.client(), erp_names=erp or Erp())


# ---- approve -----------------------------------------------------------------------------------


def test_approve_hold_submits_one_webhook_and_records_the_decision() -> None:
    store, actions = _store(), Actions()
    outcome = _go(store, actions, _decision())
    assert outcome.status == "APPROVED"
    assert outcome.of_action_id == f"ai-{RUN_ID}"
    assert len(actions.submits()) == 1
    assert store.rows[RUN_ID].status == "APPROVED"
    (verdict,) = store.verdicts
    assert (verdict.person, verdict.verdict, verdict.diff) == ("analyst.one", "approve", None)


def test_the_webhook_is_post_to_the_action_path_with_bearer_and_idempotency_key() -> None:
    store, actions = _store(), Actions()
    _go(store, actions, _decision())
    request = actions.submits()[0]
    assert request.method == "POST"
    assert request.url.path == "/actions/HoldInvoice"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["idempotency-key"] == f"ai-{RUN_ID}"
    assert request.headers["content-type"] == "application/json"


def test_the_webhook_body_follows_the_action_service_contract() -> None:
    store, actions = _store(), Actions()
    _go(store, actions, _decision())
    body = actions.body()
    assert body["of_action_id"] == f"ai-{RUN_ID}"
    assert body["action_type"] == "HoldInvoice"
    assert body["actor_id"] == "analyst.one"
    assert body["target_type"] == "Invoice"
    assert body["target_key"] == INVOICE_KEY
    assert body["erp_name"] == "ACC-PINV-2026-0001"
    assert body["contract_version"] == 1
    assert body["params"]["exception_id"] == "exc.r1.inv.bpi.1001"


def test_the_reason_text_carries_the_ai_run_id() -> None:
    store, actions = _store(), Actions()
    _go(store, actions, _decision())
    assert body_reason(actions) == f"Invoice is above the receipt value. ai_run={RUN_ID}"


def body_reason(actions: Actions) -> str:
    return str(actions.body()["params"]["reason"])


def test_approve_purchase_order_carries_ai_run_in_the_comment() -> None:
    store = _store(_run(action="ApprovePurchaseOrder"))
    actions = Actions()
    outcome = _go(store, actions, _decision())
    assert outcome.status == "APPROVED"
    body = actions.body()
    assert body["action_type"] == "ApprovePurchaseOrder"
    assert body["target_type"] == "PurchaseOrder"
    assert body["erp_name"] == "PO-0001"
    assert body["params"]["comment"] == f"Within tolerance. ai_run={RUN_ID}"


def test_supplier_query_is_a_draft_unless_send_is_clicked() -> None:
    store = _store(_run(action="OpenSupplierQuery"))
    actions = Actions()
    _go(store, actions, _decision())
    body = actions.body()
    assert body["action_type"] == "OpenSupplierQuery"
    assert body["target_type"] == "Supplier"
    assert body["erp_name"] is None
    assert body["target_key"] == SUPPLIER
    assert body["params"]["draft_approved_by"] == "analyst.one"
    assert body["params"]["subject"] == "Query on order"
    assert "confirmSend" not in body["params"]


def test_supplier_query_with_send_sets_confirm_send_and_keeps_the_run_id_in_the_key() -> None:
    store = _store(_run(action="OpenSupplierQuery"))
    actions = Actions()
    _go(store, actions, _decision(send=True))
    body = actions.body()
    assert body["params"]["confirmSend"] is True
    assert body["of_action_id"] == f"ai-{RUN_ID}"  # the route has no reason field to carry it


def test_no_action_approved_is_recorded_without_any_webhook() -> None:
    store = _store(_run(action="NO_ACTION"))
    actions = Actions()
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.of_action_id) == ("APPROVED", None)
    assert actions.requests == []
    assert store.rows[RUN_ID].status == "APPROVED"


def test_a_live_precheck_runs_first_when_the_target_is_projected() -> None:
    store, actions = _store(), Actions()
    _go(store, actions, _decision())
    paths = [r.url.path for r in actions.requests]
    assert paths == ["/actions/HoldInvoice/precheck", "/actions/HoldInvoice"]


def test_an_unprojected_hold_is_refused_before_any_call() -> None:
    store, actions = _store(), Actions()
    outcome = _go(store, actions, _decision(), erp=Erp({}))
    assert (outcome.status, outcome.reason) == ("REFUSED", "NOT_PROJECTED")
    assert actions.requests == []
    assert store.rows[RUN_ID].status == "PROPOSED"


def test_a_failed_precheck_is_refused_and_the_run_stays_pending() -> None:
    store = _store()
    actions = Actions(
        precheck=lambda: httpx.Response(
            200, json={"ok": False, "reason_code": "STATE_ON_HOLD", "message": ""}
        )
    )
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "STATE_ON_HOLD")
    assert actions.submits() == []
    assert store.rows[RUN_ID].status == "PROPOSED"


def test_a_refused_webhook_gives_its_reason_code_and_no_decision() -> None:
    store = _store()
    actions = Actions(
        submit=lambda: httpx.Response(
            409, json={"status": "refused", "reason_code": "AUTHORITY_MISSING"}
        )
    )
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.reason) == ("DISPATCH_REFUSED", "AUTHORITY_MISSING")
    assert store.rows[RUN_ID].status == "DISPATCH_REFUSED"
    assert store.verdicts == []


def test_an_unreachable_action_service_is_refused_without_a_traceback_text() -> None:
    store = _store()
    outcome = _go(store, Actions(raises=True), _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "ACTIONS_UNAVAILABLE")
    assert store.rows[RUN_ID].status == "PROPOSED"
    assert TOKEN not in repr(outcome)


def test_a_non_json_reply_from_the_service_is_refused_with_a_fixed_code() -> None:
    store = _store()
    actions = Actions(submit=lambda: httpx.Response(500, text="<html>boom " + TOKEN + "</html>"))
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.reason) == ("DISPATCH_PENDING", "ACTIONS_UNAVAILABLE")
    assert TOKEN not in repr(outcome)


# ---- edit ----------------------------------------------------------------------------------------


def test_edit_submits_the_edited_text_and_stores_the_diff() -> None:
    store, actions = _store(), Actions()
    outcome = _go(
        store, actions, _decision(verdict="edit", edits={"reason": "Hold: quantity short by 2."})
    )
    assert outcome.status == "EDITED"
    assert actions.body()["params"]["reason"] == f"Hold: quantity short by 2. ai_run={RUN_ID}"
    (verdict,) = store.verdicts
    assert verdict.verdict == "edit"
    assert verdict.diff is not None and "-Invoice is above the receipt value." in verdict.diff
    assert "+Hold: quantity short by 2." in verdict.diff


def test_edit_without_a_change_is_refused() -> None:
    store, actions = _store(), Actions()
    outcome = _go(
        store,
        actions,
        _decision(verdict="edit", edits={"reason": "Invoice is above the receipt value."}),
    )
    assert (outcome.status, outcome.reason) == ("REFUSED", "NO_CHANGE")
    assert actions.requests == []


def test_edit_of_a_field_the_person_may_not_change_is_refused() -> None:
    store, actions = _store(), Actions()
    outcome = _go(store, actions, _decision(verdict="edit", edits={"override_reason": "x"}))
    assert (outcome.status, outcome.reason) == ("REFUSED", "EDIT_NOT_ALLOWED")
    assert actions.requests == []


def test_edit_needs_edits() -> None:
    store = _store()
    outcome = _go(store, Actions(), _decision(verdict="edit", edits=None))
    assert (outcome.status, outcome.reason) == ("REFUSED", "NO_CHANGE")


def test_edited_supplier_draft_changes_subject_and_body() -> None:
    store = _store(_run(action="OpenSupplierQuery"))
    actions = Actions()
    _go(
        store,
        actions,
        _decision(verdict="edit", edits={"subject": "Quantity query", "body": "Please confirm."}),
    )
    body = actions.body()
    assert body["params"]["subject"] == "Quantity query"
    assert body["params"]["body"] == "Please confirm."
    assert body["params"]["draft_approved_by"] == "analyst.one"


# ---- reject --------------------------------------------------------------------------------------


def test_reject_stores_the_feedback_and_calls_nothing() -> None:
    store, actions = _store(), Actions()
    outcome = _go(store, actions, _decision(verdict="reject", note="The receipt was posted late."))
    assert outcome.status == "REJECTED"
    assert actions.requests == []
    assert store.rows[RUN_ID].status == "REJECTED"
    (verdict,) = store.verdicts
    assert (verdict.verdict, verdict.note, verdict.diff) == (
        "reject",
        "The receipt was posted late.",
        None,
    )


def test_reject_needs_a_note() -> None:
    outcome = _go(_store(), Actions(), _decision(verdict="reject", note=" "))
    assert (outcome.status, outcome.reason) == ("REFUSED", "NOTE_REQUIRED")


# ---- refusals before anything happens ------------------------------------------------------------


@pytest.mark.parametrize("person", ["Analyst.One", "1analyst", "a b", "", "a@b", "analyst\n"])
def test_a_person_must_match_the_database_pattern(person: str) -> None:
    assert valid_person(person) is False
    store, actions = _store(), Actions()
    outcome = _go(store, actions, _decision(person=person))
    assert (outcome.status, outcome.reason) == ("REFUSED", "PERSON_INVALID")
    assert actions.requests == []


def test_a_person_pattern_accepts_the_stored_form() -> None:
    assert valid_person("analyst.one") is True
    assert valid_person("a1.b2") is True


def test_an_unknown_run_is_refused() -> None:
    outcome = _go(MemoryRunStore(), Actions(), _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "RUN_NOT_FOUND")


def test_a_blocked_run_cannot_be_approved() -> None:
    store, actions = _store(_run(status="BLOCKED")), Actions()
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "RUN_NOT_PENDING")
    assert actions.requests == []


def test_a_decided_run_cannot_be_decided_again() -> None:
    store, actions = _store(), Actions()
    _go(store, actions, _decision())
    second = _go(store, actions, _decision())
    assert (second.status, second.reason) == ("REFUSED", "RUN_NOT_PENDING")
    assert len(actions.submits()) == 1


def test_a_supplier_that_is_not_the_one_of_record_is_refused() -> None:
    run = _run(action="OpenSupplierQuery")
    draft = {"to_supplier_key": "sup.other.9", "subject": "s", "body": "b"}
    run = RunRecord(**{**run.__dict__, "output": _output("OpenSupplierQuery", {}, draft, SUPPLIER)})
    store, actions = _store(run), Actions()
    outcome = _go(store, actions, _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "SUPPLIER_MISMATCH")
    assert actions.requests == []


def test_a_supplier_query_without_a_draft_is_refused() -> None:
    run = _run(action="OpenSupplierQuery")
    run = RunRecord(**{**run.__dict__, "output": _output("OpenSupplierQuery", {}, None, SUPPLIER)})
    outcome = _go(_store(run), Actions(), _decision())
    assert (outcome.status, outcome.reason) == ("REFUSED", "NO_DRAFT")


def test_the_action_client_repr_never_shows_the_token() -> None:
    client = ActionsClient(base_url=ACTIONS_URL, token=TOKEN)
    assert TOKEN not in repr(client)
    assert TOKEN not in str(client)


def test_only_the_review_module_talks_to_the_action_service() -> None:
    """Gate G7.8 in the package: nothing else imports the review module or httpx, so the run path
    cannot reach the action service (the CLI calls review, and only it)."""
    offenders: list[str] = []
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if path.name != "review.py" and (name == "httpx" or name.startswith("httpx.")):
                    offenders.append(f"{path.name}: {name}")
                if path.name not in {"review.py", "cli.py"} and name.startswith(
                    "ct_assistant.review"
                ):
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []


def test_concurrent_rejection_during_precheck_prevents_submission() -> None:
    store = _store()
    entered = Event()
    release = Event()

    def precheck() -> httpx.Response:
        entered.set()
        assert release.wait(3)
        return httpx.Response(200, json={"ok": True, "reason_code": "OK"})

    actions = Actions(precheck=precheck)
    with ThreadPoolExecutor(max_workers=2) as pool:
        approval = pool.submit(_go, store, actions, _decision())
        assert entered.wait(3)
        result = _go(store, actions, Decision(RUN_ID, "analyst.two", "reject", note="Reject"))
        assert result.status == "REJECTED"
        release.set()
        assert approval.result(timeout=3).reason == "RUN_NOT_PENDING"
    assert not actions.submits()
    assert store.rows[RUN_ID].status == "REJECTED"
    assert len(store.verdicts) == 1


def test_reservation_prevents_reject_and_competing_approval_during_submit() -> None:
    store = _store()
    entered = Event()
    release = Event()

    def submit() -> httpx.Response:
        entered.set()
        assert release.wait(3)
        return httpx.Response(202, json={"status": "accepted", "of_action_id": f"ai-{RUN_ID}"})

    actions = Actions(submit=submit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        approval = pool.submit(_go, store, actions, _decision())
        assert entered.wait(3)
        rejected = _go(store, actions, Decision(RUN_ID, "analyst.two", "reject", note="Reject"))
        assert rejected.reason == "DISPATCH_RESERVED"
        retry = _go(store, actions, _decision())
        assert retry.reason == "DISPATCH_IN_PROGRESS"
        release.set()
        assert approval.result(timeout=3).status == "APPROVED"
    assert len(actions.submits()) == 1
    assert store.rows[RUN_ID].status == "APPROVED"
    assert [v.verdict for v in store.verdicts] == ["approve"]


def test_lost_accepted_reply_reconciles_same_id_and_body_even_if_precheck_changed() -> None:
    store = _store()
    accepted: list[bytes] = []

    class LostReply(Actions):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if not request.url.path.endswith("/precheck"):
                self.requests.append(request)
                accepted.append(request.content)
                raise httpx.ReadTimeout("lost accepted receipt")
            return super().handler(request)

    initial = LostReply()
    outcome = _go(store, initial, _decision())
    assert outcome.status == "DISPATCH_PENDING"
    assert store.dispatches[RUN_ID].state == "UNCERTAIN"
    assert (
        _go(store, initial, Decision(RUN_ID, "analyst.two", "reject", note="Reject")).reason
        == "DISPATCH_RESERVED"
    )
    assert (
        _go(store, initial, Decision(RUN_ID, "analyst.two", "approve")).reason
        == "DISPATCH_RESERVED"
    )

    replay = Actions(
        submit=lambda: httpx.Response(
            200,
            json={
                "status": "accepted",
                "of_action_id": f"ai-{RUN_ID}",
                "duplicate": True,
            },
        )
    )
    receipt = _go(store, replay, _decision(), erp=Erp({}))
    assert receipt.status == "APPROVED"
    assert len(replay.requests) == 1  # no mutable re-precheck/reconstruction on reconciliation
    assert replay.requests[0].content == accepted[0]
    assert replay.requests[0].headers["Idempotency-Key"] == f"ai-{RUN_ID}"
    assert store.dispatches[RUN_ID].attempt == 2
    assert len(store.verdicts) == 1


def test_process_loss_before_settle_recovers_identical_intent_after_lease() -> None:
    store = _store()
    original = store.settle

    def fail(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("simulated process/DB loss after acceptance")

    store.settle = fail  # type: ignore[method-assign]
    accepted = Actions()
    with pytest.raises(RuntimeError):
        _go(store, accepted, _decision())
    store.settle = original  # type: ignore[method-assign]
    assert store.rows[RUN_ID].status == "DISPATCH_PENDING"
    record = store.dispatches[RUN_ID]
    store.dispatches[RUN_ID] = replace(record, lease_until=datetime.now(UTC) - timedelta(seconds=1))
    replay = Actions(
        submit=lambda: httpx.Response(
            200,
            json={
                "status": "accepted",
                "of_action_id": f"ai-{RUN_ID}",
                "duplicate": True,
            },
        )
    )
    assert _go(store, replay, _decision()).status == "APPROVED"
    assert replay.body() == accepted.body()
    assert len(store.verdicts) == 1


@pytest.mark.parametrize(
    "status, payload",
    [
        (503, {"status": "error", "reason_code": "ERP_UNAVAILABLE"}),
        (500, {"status": "error", "reason_code": "INTERNAL_ERROR"}),
        (409, {"status": "refused", "reason_code": "ID_REUSED"}),
        (202, {"status": "accepted", "of_action_id": "different"}),
        (200, {"status": "accepted", "of_action_id": f"ai-{RUN_ID}", "duplicate": False}),
    ],
)
def test_uncertain_or_mismatched_receipt_never_reopens_rejection(
    status: int, payload: dict[str, Any]
) -> None:
    store = _store()
    actions = Actions(submit=lambda: httpx.Response(status, json=payload))
    response = _go(store, actions, _decision())
    assert response.status == "DISPATCH_PENDING"
    assert store.dispatches[RUN_ID].state == "UNCERTAIN"
    assert (
        _go(store, actions, Decision(RUN_ID, "analyst.two", "reject", note="Reject")).reason
        == "DISPATCH_RESERVED"
    )
    assert not store.verdicts


def test_refusal_after_uncertainty_leaves_reservation_for_reconciliation() -> None:
    store = _store()
    initial = Actions(
        submit=lambda: httpx.Response(
            503, json={"status": "error", "reason_code": "ERP_UNAVAILABLE"}
        )
    )
    assert _go(store, initial, _decision()).status == "DISPATCH_PENDING"
    refusal = Actions(
        submit=lambda: httpx.Response(
            409, json={"status": "refused", "reason_code": "AUTHORITY_MISSING"}
        )
    )
    assert _go(store, refusal, _decision()).status == "DISPATCH_PENDING"
    assert store.dispatches[RUN_ID].state == "UNCERTAIN"
    assert not store.verdicts


def test_inconsistent_wire_digest_blocks_without_network_or_claim() -> None:
    store = _store()
    actions = Actions(submit=lambda: httpx.Response(503, json={"status": "error"}))
    assert _go(store, actions, _decision()).status == "DISPATCH_PENDING"
    rec = store.dispatches[RUN_ID]
    # Deliberately corrupt a memory-only receipt fixture; actual SQL guard refuses mutation.
    store.dispatches[RUN_ID] = replace(rec, intent=replace(rec.intent, wire_sha256="a" * 64))
    previous = len(actions.requests)
    result = _go(store, actions, _decision())
    assert result.status == "DISPATCH_PENDING"
    assert result.reason == "DISPATCH_WIRE_MISMATCH"
    assert len(actions.requests) == previous
    assert store.dispatches[RUN_ID].attempt == 1
