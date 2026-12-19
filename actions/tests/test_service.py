"""The service's decision (PHASE_5_PLAN A4-A6): authority, pre-check and lock, no database.

`evaluate` runs the read-only pre-check and then the authority matrix, and returns the verdict the
database writer records. The authority table is the real actions/config/authority.json.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from doubles import FakeErp, FakeSpec

from ct_actions.authority import ActionType, Person, load_persons
from ct_actions.ports import ActionContext, ErpRefused, ErpTimeout, PreCheck
from ct_actions.service import Verdict, actor_for, evaluate

AUTHORITY = Path(__file__).resolve().parents[1] / "config" / "authority.json"


def persons() -> dict[str, Person]:
    return load_persons(json.loads(AUTHORITY.read_text(encoding="utf-8")))


def ctx(action: ActionType, target: str = "PINV-1") -> ActionContext:
    return ActionContext(
        action_id="act.ct.pure-1",
        action_type=action,
        target=target,
        on_behalf_of="x",
        params={},
        reason="check",
        scenario_ts="2026-12-19",
    )


def decide(
    spec: FakeSpec,
    action: ActionType,
    *,
    actor: str,
    approver: str | None = None,
    requester: str | None = None,
    second: str | None = None,
    undo: bool = False,
) -> Verdict:
    table = persons()
    return evaluate(
        FakeErp(),
        spec,
        ctx(action),
        action_type=action,
        actor=actor,
        approver=approver,
        requester=requester,
        persons=table,
        second_approver=second,
        is_undo=undo,
    )


def test_a_clerk_may_hold_when_the_pre_check_passes() -> None:
    spec = FakeSpec()
    verdict = decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk")
    assert verdict.accepted
    assert verdict.reason == "allowed"
    assert verdict.pre is not None
    assert verdict.pre.modified == "m1"
    assert spec.calls == ["precheck"]


def test_a_person_without_a_role_is_refused_with_the_authority_code() -> None:
    verdict = decide(FakeSpec(), ActionType.HOLD_INVOICE, actor="nora.norole")
    assert not verdict.accepted
    assert verdict.reason == "role_missing"


def test_a_spec_that_requires_confirmation_refuses_until_the_caller_confirms() -> None:
    spec = FakeSpec(requires_confirmation=True)
    table = persons()
    kwargs = {
        "action_type": ActionType.HOLD_INVOICE,
        "actor": "ana.clerk",
        "approver": None,
        "requester": "ana.clerk",
        "persons": table,
        "requires_confirmation": True,
    }
    refused = evaluate(FakeErp(), spec, ctx(ActionType.HOLD_INVOICE), **kwargs)  # type: ignore[arg-type]
    assert not refused.accepted
    assert refused.reason == "CONFIRMATION_REQUIRED"
    allowed = evaluate(
        FakeErp(),
        spec,
        ctx(ActionType.HOLD_INVOICE),
        confirmed=True,
        **kwargs,  # type: ignore[arg-type]
    )
    assert allowed.accepted


def test_a_failed_pre_check_refuses_with_its_fixed_code() -> None:
    spec = FakeSpec(precheck_result=PreCheck(ok=False, reason_code="ALREADY_HELD"))
    verdict = decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk")
    assert not verdict.accepted
    assert verdict.reason == "ALREADY_HELD"


def test_authority_is_decided_before_the_pre_check_outcome_is_used() -> None:
    # Mia holds AP_MANAGER only, so she is not an APPROVER: refused even though the pre-check fails.
    failing = PreCheck(
        ok=False, reason_code="ALREADY_HELD", modified="m1", total_eur=Decimal("100")
    )
    spec = FakeSpec(precheck_result=failing)
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="mia.manager",
        approver="mia.manager",
        requester="ben.buyer",
    )
    assert verdict.reason == "role_missing"


def test_an_erp_read_failure_refuses_with_a_fixed_code() -> None:
    spec = FakeSpec(precheck_error=ErpTimeout("ERP_TIMEOUT"))
    verdict = decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk")
    assert not verdict.accepted
    assert verdict.reason == "ERP_UNAVAILABLE"


def test_an_erp_refusal_on_read_refuses_too() -> None:
    spec = FakeSpec(precheck_error=ErpRefused("ERP_REFUSED", 403))
    verdict = decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk")
    assert verdict.reason == "ERP_UNAVAILABLE"


def test_a_pre_check_without_a_lock_is_refused() -> None:
    spec = FakeSpec(precheck_result=PreCheck(ok=True, reason_code="OK", modified=None))
    verdict = decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk")
    assert verdict.reason == "NO_LOCK"


def test_release_over_ten_thousand_needs_a_second_distinct_manager() -> None:
    big = PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("12000"))
    spec = FakeSpec(precheck_result=big, undo_type=ActionType.HOLD_INVOICE)
    missing = decide(spec, ActionType.RELEASE_INVOICE, actor="mia.manager", approver="mia.manager")
    assert missing.reason == "second_approver_missing"
    same = decide(
        spec,
        ActionType.RELEASE_INVOICE,
        actor="mia.manager",
        approver="mia.manager",
        second="mia.manager",
    )
    assert same.reason == "second_approver_same_person"
    other = decide(
        spec,
        ActionType.RELEASE_INVOICE,
        actor="mia.manager",
        approver="mia.manager",
        second="mo.manager2",
    )
    assert other.accepted


def test_release_without_a_total_is_refused_as_an_invalid_amount() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=None)
    )
    verdict = decide(spec, ActionType.RELEASE_INVOICE, actor="mia.manager", approver="mia.manager")
    assert verdict.reason == "invalid_amount"


def test_hold_without_a_total_is_still_allowed() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=None)
    )
    assert decide(spec, ActionType.HOLD_INVOICE, actor="ana.clerk").accepted


def test_the_approver_may_not_be_the_requester_of_a_po() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("900"))
    )
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="alex.approver",
        approver="alex.approver",
        requester="alex.approver",
    )
    assert verdict.reason == "requester_approves_own"


def test_an_undo_of_an_approval_by_the_person_who_raised_it_is_accepted() -> None:
    # The undo of a hold resumes the PO as its own action (lead decision B): the same person may
    # run it, because a reversal is not a new approval.
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("900"))
    )
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="alex.approver",
        approver="alex.approver",
        requester="alex.approver",
        undo=True,
    )
    assert verdict.accepted
    assert verdict.reason == "allowed"


def test_an_ordinary_approval_by_the_person_who_raised_it_is_still_refused_in_service() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("900"))
    )
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="alex.approver",
        approver="alex.approver",
        requester="alex.approver",
    )
    assert not verdict.accepted
    assert verdict.reason == "requester_approves_own"


def test_an_approver_limit_below_the_grand_total_is_refused() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(
            ok=True, reason_code="OK", modified="m1", total_eur=Decimal("5000")
        )
    )
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="sam.approver",
        approver="sam.approver",
        requester="ben.buyer",
    )
    assert verdict.reason == "limit_below_total"


def test_an_approval_within_limit_by_another_person_is_allowed() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("900"))
    )
    verdict = decide(
        spec,
        ActionType.APPROVE_PO,
        actor="alex.approver",
        approver="alex.approver",
        requester="ben.buyer",
    )
    assert verdict.accepted


def test_a_po_approval_without_the_raiser_is_refused() -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=Decimal("900"))
    )
    verdict = decide(spec, ActionType.APPROVE_PO, actor="alex.approver", approver="alex.approver")
    assert verdict.reason == "requester_missing"


def test_the_actor_of_release_and_approval_is_the_approver_and_of_the_rest_the_requester() -> None:
    assert actor_for(ActionType.RELEASE_INVOICE, "a", "b") == "b"
    assert actor_for(ActionType.APPROVE_PO, "a", "b") == "b"
    assert actor_for(ActionType.HOLD_INVOICE, "a", None) == "a"
    assert actor_for(ActionType.RAISE_PO, "a", None) == "a"
    assert actor_for(ActionType.SUPPLIER_QUERY, "a", "b") == "a"


@pytest.mark.parametrize("action", [ActionType.RAISE_PO, ActionType.SUPPLIER_QUERY])
def test_the_pre_check_runs_before_the_authority_for_every_action(action: ActionType) -> None:
    spec = FakeSpec(
        precheck_result=PreCheck(ok=True, reason_code="OK", modified="m1", total_eur=None)
    )
    decide(spec, action, actor="ben.buyer", approver="ana.clerk")
    assert spec.calls[0] == "precheck"


def test_an_undo_carries_the_saved_hold_comment_as_its_reason() -> None:
    """A release undone is a hold with the comment the release saved (A9, G5.1, G5.7): the hold
    writes the reason as its hold_comment, so the reason of the compensating action is that comment.
    Any other undo keeps the note of the undo as its reason."""
    from ct_actions.service import undo_reason

    assert undo_reason("act.ct.1", {"reason": "duplicate check"}) == "duplicate check"
    assert undo_reason("act.ct.1", {"saved_comment": "x"}) == "undo of act.ct.1"
    assert undo_reason("act.ct.1", {"reason": "  "}) == "undo of act.ct.1"
    assert undo_reason("act.ct.1", {"reason": None}) == "undo of act.ct.1"


# --- C4 and C5: pure helpers of the service ----------------------------------------------------


def test_a_supplier_query_draft_approver_is_the_authority_checked_approver() -> None:
    from ct_actions.service import draft_params

    params = draft_params(
        ActionType.SUPPLIER_QUERY, {"draft_approved_by": "mia.manager"}, "alex.approver"
    )
    assert params["draft_approved_by"] == "alex.approver"
    untouched = draft_params(ActionType.HOLD_INVOICE, {"reason": "r"}, None)
    assert untouched == {"reason": "r"}


def test_an_approval_takes_its_requester_from_the_po_when_the_contract_has_none() -> None:
    from ct_actions.ports import PreCheck
    from ct_actions.service import effective_requester

    pre = PreCheck(ok=True, reason_code="OK", modified="m1", before={"requester": "ben.buyer"})
    assert effective_requester(ActionType.APPROVE_PO, "", pre) == "ben.buyer"
    assert effective_requester(ActionType.APPROVE_PO, "given.user", pre) == "given.user"
    empty = PreCheck(ok=True, reason_code="OK", modified="m1", before={"requester": None})
    assert effective_requester(ActionType.APPROVE_PO, "", empty) == ""
    assert effective_requester(ActionType.APPROVE_PO, "", None) == ""


def test_the_action_hash_follows_the_state() -> None:
    from ct_actions.service import action_hash

    base = {"id": "act.ct.1", "state": "REQUESTED", "org_id": "org.ct.test", "ai_assisted": False}
    requested = action_hash(base)
    accepted = action_hash({**base, "state": "ACCEPTED"})
    assert len(requested) == 64
    assert requested != accepted
    assert action_hash(dict(base)) == requested
