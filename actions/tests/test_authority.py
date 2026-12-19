"""Authority matrix of the action service (PHASE_5_PLAN A4, DESIGN section 7). Pure, no database."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import pytest

from ct_actions.authority import (
    ActionType,
    Decision,
    Person,
    Reason,
    Role,
    check,
    load_persons,
)

RAW: Mapping[str, Any] = {
    "persons": {
        "ana.clerk": {"roles": ["AP_CLERK"], "limit_eur": "0", "enabled": True},
        "mia.manager": {"roles": ["AP_MANAGER"], "limit_eur": "0", "enabled": True},
        "mo.manager2": {"roles": ["AP_MANAGER"], "limit_eur": "0", "enabled": True},
        "ben.buyer": {"roles": ["BUYER"], "limit_eur": "0", "enabled": True},
        "alex.approver": {"roles": ["APPROVER"], "limit_eur": "50000", "enabled": True},
        "sam.approver": {"roles": ["APPROVER"], "limit_eur": "1000", "enabled": True},
        "nora.norole": {"roles": [], "limit_eur": "0", "enabled": True},
        "dan.disabled": {
            "roles": ["AP_MANAGER", "APPROVER"],
            "limit_eur": "50000",
            "enabled": False,
        },
    }
}

TABLE: Mapping[str, Person] = load_persons(RAW)


def _check(
    action: str,
    actor: str,
    total: str,
    *,
    approver: str | None = None,
    requester: str | None = None,
    second: str | None = None,
    undo: bool = False,
) -> Decision:
    return check(
        action,
        actor,
        approver,
        requester,
        Decimal(total),
        TABLE,
        second_approver=second,
        is_undo=undo,
    )


# --- hold invoice: AP_CLERK or AP_MANAGER -------------------------------------------------


@pytest.mark.parametrize("actor", ["ana.clerk", "mia.manager"])
def test_hold_allowed_for_clerk_and_manager(actor: str) -> None:
    decision = _check(ActionType.HOLD_INVOICE, actor, "250.00")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["ben.buyer", "alex.approver", "nora.norole"])
def test_hold_refused_without_ap_role(actor: str) -> None:
    decision = _check(ActionType.HOLD_INVOICE, actor, "250.00")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_hold_refused_for_disabled_person_even_with_a_role() -> None:
    decision = _check(ActionType.HOLD_INVOICE, "dan.disabled", "250.00")
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)


def test_hold_refused_for_unknown_person() -> None:
    decision = _check(ActionType.HOLD_INVOICE, "zoe.nobody", "250.00")
    assert decision == Decision(allowed=False, reason=Reason.UNKNOWN_PERSON)


@pytest.mark.parametrize("actor", ["assistant", "system", ""])
def test_non_person_actors_have_no_role(actor: str) -> None:
    decision = _check(ActionType.HOLD_INVOICE, actor, "250.00")
    assert decision == Decision(allowed=False, reason=Reason.NOT_A_PERSON)


# --- release invoice: AP_MANAGER, second distinct AP_MANAGER over 10,000 EUR ----------------


def test_release_at_exactly_10000_needs_no_second_approver() -> None:
    decision = _check(ActionType.RELEASE_INVOICE, "mia.manager", "10000.00", approver="mia.manager")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_release_over_10000_by_one_cent_without_second_approver_is_refused() -> None:
    decision = _check(ActionType.RELEASE_INVOICE, "mia.manager", "10000.01", approver="mia.manager")
    assert decision == Decision(allowed=False, reason=Reason.SECOND_APPROVER_MISSING)


def test_release_over_10000_with_distinct_second_manager_is_allowed() -> None:
    decision = _check(
        ActionType.RELEASE_INVOICE,
        "mia.manager",
        "25000.00",
        approver="mia.manager",
        second="mo.manager2",
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_release_over_10000_same_person_twice_is_refused() -> None:
    decision = _check(
        ActionType.RELEASE_INVOICE,
        "mia.manager",
        "25000.00",
        approver="mia.manager",
        second="mia.manager",
    )
    assert decision == Decision(allowed=False, reason=Reason.SECOND_APPROVER_SAME_PERSON)


def test_release_under_threshold_ignores_a_second_approver_that_is_not_a_manager() -> None:
    decision = _check(
        ActionType.RELEASE_INVOICE,
        "mia.manager",
        "9999.99",
        approver="mia.manager",
        second="ana.clerk",
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("second", ["ana.clerk", "dan.disabled", "zoe.nobody", "assistant"])
def test_release_over_10000_second_approver_must_be_an_enabled_manager(second: str) -> None:
    decision = _check(
        ActionType.RELEASE_INVOICE,
        "mia.manager",
        "10000.01",
        approver="mia.manager",
        second=second,
    )
    assert decision == Decision(allowed=False, reason=Reason.SECOND_APPROVER_INVALID)


def test_release_by_clerk_is_refused_even_under_threshold() -> None:
    decision = _check(ActionType.RELEASE_INVOICE, "ana.clerk", "100.00", approver="ana.clerk")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_release_by_clerk_over_threshold_is_refused_for_role_first() -> None:
    decision = _check(
        ActionType.RELEASE_INVOICE,
        "ana.clerk",
        "20000.00",
        approver="ana.clerk",
        second="mo.manager2",
    )
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_release_approver_must_be_the_acting_person() -> None:
    decision = _check(ActionType.RELEASE_INVOICE, "mia.manager", "100.00", approver="mo.manager2")
    assert decision == Decision(allowed=False, reason=Reason.APPROVER_NOT_ACTOR)


# --- raise PO: BUYER ---------------------------------------------------------------------------


def test_raise_po_allowed_for_buyer() -> None:
    decision = _check(ActionType.RAISE_PO, "ben.buyer", "5000.00")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["ana.clerk", "mia.manager", "alex.approver", "nora.norole"])
def test_raise_po_refused_for_everyone_else(actor: str) -> None:
    decision = _check(ActionType.RAISE_PO, actor, "5000.00")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


# --- approve PO: APPROVER, limit covers the total, not the requester ---------------------------


def test_approve_po_at_exactly_the_limit_is_allowed() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "50000.00",
        approver="alex.approver",
        requester="ben.buyer",
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_approve_po_one_cent_over_the_limit_is_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "50000.01",
        approver="alex.approver",
        requester="ben.buyer",
    )
    assert decision == Decision(allowed=False, reason=Reason.LIMIT_BELOW_TOTAL)


def test_approve_po_small_limit_boundary() -> None:
    ok = _check(
        ActionType.APPROVE_PO,
        "sam.approver",
        "1000.00",
        approver="sam.approver",
        requester="ben.buyer",
    )
    over = _check(
        ActionType.APPROVE_PO,
        "sam.approver",
        "1000.01",
        approver="sam.approver",
        requester="ben.buyer",
    )
    assert ok.allowed
    assert over == Decision(allowed=False, reason=Reason.LIMIT_BELOW_TOTAL)


def test_requester_cannot_approve_their_own_po() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        requester="alex.approver",
    )
    assert decision == Decision(allowed=False, reason=Reason.REQUESTER_APPROVES_OWN)


def test_approve_po_by_buyer_is_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "ben.buyer",
        "100.00",
        approver="ben.buyer",
        requester="sam.approver",
    )
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_approve_po_by_person_with_empty_roles_is_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "nora.norole",
        "100.00",
        approver="nora.norole",
        requester="ben.buyer",
    )
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_approve_po_by_disabled_approver_is_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "dan.disabled",
        "100.00",
        approver="dan.disabled",
        requester="ben.buyer",
    )
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)


def test_approve_po_approver_must_be_the_acting_person() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="sam.approver",
        requester="ben.buyer",
    )
    assert decision == Decision(allowed=False, reason=Reason.APPROVER_NOT_ACTOR)


# --- open supplier query: BUYER or AP_CLERK, after a person approved the draft -----------------


@pytest.mark.parametrize("actor", ["ben.buyer", "ana.clerk"])
def test_supplier_query_allowed_for_buyer_or_clerk_after_draft_approval(actor: str) -> None:
    decision = _check(
        ActionType.SUPPLIER_QUERY,
        actor,
        "0.00",
        approver="alex.approver",
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["mia.manager", "alex.approver", "nora.norole"])
def test_supplier_query_refused_for_other_roles(actor: str) -> None:
    decision = _check(ActionType.SUPPLIER_QUERY, actor, "0.00", approver="alex.approver")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


@pytest.mark.parametrize(
    "approver",
    [None, "assistant", "system", "zoe.nobody", "dan.disabled"],
)
def test_supplier_query_needs_the_draft_approved_by_an_enabled_person(approver: str | None) -> None:
    decision = _check(ActionType.SUPPLIER_QUERY, "ben.buyer", "0.00", approver=approver)
    assert decision == Decision(allowed=False, reason=Reason.DRAFT_NOT_APPROVED_BY_PERSON)


# --- compensating undo (task 5.4b): delete draft PO, hold PO, close query ---------------------


def test_delete_draft_po_allowed_for_buyer() -> None:
    decision = _check(ActionType.DELETE_DRAFT_PO, "ben.buyer", "5000.00")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["ana.clerk", "mia.manager", "alex.approver", "nora.norole"])
def test_delete_draft_po_refused_without_the_buyer_role(actor: str) -> None:
    decision = _check(ActionType.DELETE_DRAFT_PO, actor, "5000.00")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_delete_draft_po_refused_for_a_disabled_person_even_with_other_roles() -> None:
    decision = _check(ActionType.DELETE_DRAFT_PO, "dan.disabled", "5000.00")
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)


def test_delete_draft_po_refused_for_unknown_person() -> None:
    decision = _check(ActionType.DELETE_DRAFT_PO, "zoe.nobody", "5000.00")
    assert decision == Decision(allowed=False, reason=Reason.UNKNOWN_PERSON)


def test_hold_po_allowed_for_approver_at_exactly_the_limit() -> None:
    decision = _check(ActionType.HOLD_PO, "alex.approver", "50000.00", approver="alex.approver")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("requester", [None, "", "alex.approver", "ben.buyer"])
def test_hold_po_ignores_the_requester_rule(requester: str | None) -> None:
    # approve_PO refuses a requester who approves their own PO; hold_PO does not apply that rule.
    decision = _check(
        ActionType.HOLD_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        requester=requester,
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_hold_po_one_cent_over_the_limit_is_refused() -> None:
    decision = _check(ActionType.HOLD_PO, "sam.approver", "1000.01", approver="sam.approver")
    assert decision == Decision(allowed=False, reason=Reason.LIMIT_BELOW_TOTAL)


def test_hold_po_at_the_limit_is_allowed_for_a_small_approver() -> None:
    decision = _check(ActionType.HOLD_PO, "sam.approver", "1000.00", approver="sam.approver")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["ben.buyer", "ana.clerk", "mia.manager", "nora.norole"])
def test_hold_po_refused_without_the_approver_role(actor: str) -> None:
    decision = _check(ActionType.HOLD_PO, actor, "100.00", approver=actor)
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_hold_po_refused_for_a_disabled_approver() -> None:
    decision = _check(ActionType.HOLD_PO, "dan.disabled", "100.00", approver="dan.disabled")
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)


def test_hold_po_refused_for_unknown_person() -> None:
    decision = _check(ActionType.HOLD_PO, "zoe.nobody", "100.00", approver="zoe.nobody")
    assert decision == Decision(allowed=False, reason=Reason.UNKNOWN_PERSON)


def test_hold_po_approver_must_be_the_acting_person() -> None:
    decision = _check(ActionType.HOLD_PO, "alex.approver", "100.00", approver="sam.approver")
    assert decision == Decision(allowed=False, reason=Reason.APPROVER_NOT_ACTOR)


@pytest.mark.parametrize("actor", ["ben.buyer", "ana.clerk"])
def test_close_query_allowed_for_buyer_or_clerk_without_any_draft_approval(actor: str) -> None:
    decision = _check(ActionType.CLOSE_QUERY, actor, "0.00")
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("approver", [None, "zoe.nobody", "dan.disabled", "assistant"])
def test_close_query_does_not_need_a_draft_approver(approver: str | None) -> None:
    decision = _check(ActionType.CLOSE_QUERY, "ben.buyer", "0.00", approver=approver)
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


@pytest.mark.parametrize("actor", ["mia.manager", "alex.approver", "nora.norole"])
def test_close_query_refused_for_other_roles(actor: str) -> None:
    decision = _check(ActionType.CLOSE_QUERY, actor, "0.00", approver="alex.approver")
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_close_query_refused_for_a_disabled_person() -> None:
    decision = _check(ActionType.CLOSE_QUERY, "dan.disabled", "0.00")
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)


def test_close_query_refused_for_a_non_person_actor() -> None:
    decision = _check(ActionType.CLOSE_QUERY, "assistant", "0.00")
    assert decision == Decision(allowed=False, reason=Reason.NOT_A_PERSON)


# --- generic refusals -------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["pay_invoice", "", "HOLD_INVOICE", "delete_po"])
def test_unknown_action_type_is_refused(action: str) -> None:
    decision = _check(action, "mia.manager", "100.00")
    assert decision == Decision(allowed=False, reason=Reason.UNKNOWN_ACTION)


@pytest.mark.parametrize("total", ["-0.01", "NaN", "Infinity"])
def test_invalid_amounts_are_refused(total: str) -> None:
    decision = _check(ActionType.APPROVE_PO, "alex.approver", total, approver="alex.approver")
    assert decision == Decision(allowed=False, reason=Reason.INVALID_AMOUNT)


def test_zero_amount_is_a_valid_amount() -> None:
    decision = _check(ActionType.HOLD_INVOICE, "ana.clerk", "0.00")
    assert decision.allowed


def test_decision_reason_is_always_a_fixed_code() -> None:
    decision = _check(ActionType.HOLD_INVOICE, "zoe.nobody", "1.00")
    assert isinstance(decision.reason, Reason)
    assert decision.reason.value == "unknown_person"


def test_decision_is_frozen() -> None:
    decision = Decision(allowed=True, reason=Reason.ALLOWED)
    with pytest.raises(AttributeError):
        decision.allowed = False  # type: ignore[misc]


def test_roles_are_the_four_plan_roles() -> None:
    assert {role.value for role in Role} == {"AP_CLERK", "AP_MANAGER", "BUYER", "APPROVER"}


def test_action_types_are_the_plan_actions_and_their_undo() -> None:
    assert {action.value for action in ActionType} == {
        "hold_invoice",
        "release_invoice",
        "raise_po",
        "approve_po",
        "supplier_query",
        "delete_draft_po",
        "hold_po",
        "close_query",
    }


# --- loading persons from a dict shaped like actions/config/authority.json --------------------


def test_load_persons_builds_frozen_people_with_decimal_limits() -> None:
    alex = TABLE["alex.approver"]
    assert alex == Person(
        name="alex.approver",
        roles=frozenset({Role.APPROVER}),
        limit_eur=Decimal("50000"),
        enabled=True,
    )
    assert TABLE["nora.norole"].roles == frozenset()


def test_load_persons_refuses_an_unknown_role() -> None:
    bad: Mapping[str, Any] = {
        "persons": {"x.y": {"roles": ["CFO"], "limit_eur": "0", "enabled": True}}
    }
    with pytest.raises(ValueError, match="role"):
        load_persons(bad)


def test_load_persons_refuses_a_negative_limit() -> None:
    bad: Mapping[str, Any] = {
        "persons": {"x.y": {"roles": ["APPROVER"], "limit_eur": "-1", "enabled": True}}
    }
    with pytest.raises(ValueError, match="limit"):
        load_persons(bad)


def test_load_persons_refuses_a_non_boolean_enabled_flag() -> None:
    bad: Mapping[str, Any] = {
        "persons": {"x.y": {"roles": ["BUYER"], "limit_eur": "0", "enabled": "yes"}}
    }
    with pytest.raises(ValueError, match="enabled"):
        load_persons(bad)


def test_load_persons_refuses_a_missing_key() -> None:
    bad: Mapping[str, Any] = {"persons": {"x.y": {"roles": ["BUYER"], "enabled": True}}}
    with pytest.raises(ValueError, match="limit_eur"):
        load_persons(bad)


def test_load_persons_refuses_a_document_without_persons() -> None:
    with pytest.raises(ValueError, match="persons"):
        load_persons({})


@pytest.mark.parametrize(
    "persons",
    [
        {"": {"roles": [], "limit_eur": "0", "enabled": True}},
        {"x.y": "not a mapping"},
    ],
)
def test_load_persons_refuses_a_bad_name_or_entry(persons: Mapping[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"name|mapping"):
        load_persons({"persons": persons})


def test_load_persons_refuses_roles_that_are_not_a_list() -> None:
    bad: Mapping[str, Any] = {
        "persons": {"x.y": {"roles": "BUYER", "limit_eur": "0", "enabled": True}}
    }
    with pytest.raises(ValueError, match="list"):
        load_persons(bad)


@pytest.mark.parametrize("limit", [True, "abc", "NaN", None])
def test_load_persons_refuses_a_limit_that_is_not_a_finite_number(limit: object) -> None:
    bad: Mapping[str, Any] = {
        "persons": {"x.y": {"roles": ["APPROVER"], "limit_eur": limit, "enabled": True}}
    }
    with pytest.raises(ValueError, match="limit_eur"):
        load_persons(bad)


def test_load_persons_accepts_an_integer_limit() -> None:
    table = load_persons(
        {"persons": {"x.y": {"roles": ["APPROVER"], "limit_eur": 1000, "enabled": True}}}
    )
    assert table["x.y"].limit_eur == Decimal("1000")


@pytest.mark.parametrize("requester", [None, ""])
def test_approve_po_without_a_known_requester_is_refused(requester: str | None) -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        requester=requester,
    )
    assert decision == Decision(allowed=False, reason=Reason.REQUESTER_MISSING)


def test_the_shipped_authority_file_loads_with_its_seven_users() -> None:
    import json
    from pathlib import Path

    raw = json.loads(Path(__file__).parents[1].joinpath("config/authority.json").read_text())
    table = load_persons(raw)
    assert set(table) == {
        "ana.clerk",
        "mia.manager",
        "mo.manager2",
        "ben.buyer",
        "alex.approver",
        "sam.approver",
        "nora.norole",
    }
    assert table["sam.approver"].limit_eur == Decimal("1000")
    assert table["nora.norole"].roles == frozenset()


# --- undo of an approval: a reversal by a person who holds the role (lead decision B) -------


def test_undo_of_an_approval_by_the_person_who_raised_it_is_allowed() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        requester="alex.approver",
        undo=True,
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_undo_of_an_approval_does_not_need_a_requester_on_record() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        undo=True,
    )
    assert decision == Decision(allowed=True, reason=Reason.ALLOWED)


def test_an_ordinary_approval_by_the_person_who_raised_it_is_still_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="alex.approver",
        requester="alex.approver",
        undo=False,
    )
    assert decision == Decision(allowed=False, reason=Reason.REQUESTER_APPROVES_OWN)


def test_an_ordinary_approval_without_a_requester_is_still_refused() -> None:
    decision = _check(ActionType.APPROVE_PO, "alex.approver", "100.00", approver="alex.approver")
    assert decision == Decision(allowed=False, reason=Reason.REQUESTER_MISSING)


def test_undo_of_an_approval_still_needs_the_approver_role() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "ben.buyer",
        "100.00",
        approver="ben.buyer",
        requester="ben.buyer",
        undo=True,
    )
    assert decision == Decision(allowed=False, reason=Reason.ROLE_MISSING)


def test_undo_of_an_approval_still_enforces_the_limit() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "sam.approver",
        "1000.01",
        approver="sam.approver",
        requester="sam.approver",
        undo=True,
    )
    assert decision == Decision(allowed=False, reason=Reason.LIMIT_BELOW_TOTAL)


def test_undo_of_an_approval_still_requires_the_approver_to_be_the_actor() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "alex.approver",
        "100.00",
        approver="sam.approver",
        requester="alex.approver",
        undo=True,
    )
    assert decision == Decision(allowed=False, reason=Reason.APPROVER_NOT_ACTOR)


def test_undo_of_an_approval_by_a_disabled_person_is_refused() -> None:
    decision = _check(
        ActionType.APPROVE_PO,
        "dan.disabled",
        "100.00",
        approver="dan.disabled",
        requester="dan.disabled",
        undo=True,
    )
    assert decision == Decision(allowed=False, reason=Reason.DISABLED_PERSON)
