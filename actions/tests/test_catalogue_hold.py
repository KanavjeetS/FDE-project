"""Catalogue entries hold_invoice and release_invoice (DESIGN section 7, PHASE_5_PLAN A9)."""

from dataclasses import replace
from decimal import Decimal

import pytest
from test_catalogue_fakes import ACTION, MODIFIED, PERSON, SCENARIO_TS, FakeErp, ctx, doc

from ct_actions.authority import ActionType
from ct_actions.catalogue import hold, release
from ct_actions.ports import ErpRefused

INVOICE = "ACC-PINV-1"


def invoice(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "docstatus": 1,
        "is_return": 0,
        "outstanding_amount": "500.00",
        "grand_total": "1200.50",
        "on_hold": 0,
        "hold_comment": None,
    }
    base.update(overrides)
    return base


def erp_with(**overrides: object) -> FakeErp:
    return FakeErp(
        docs={
            ("Purchase Invoice", INVOICE): doc("Purchase Invoice", INVOICE, **invoice(**overrides))
        }
    )


# --- hold_invoice --------------------------------------------------------------------------------


def test_hold_spec_identity() -> None:
    assert hold.SPEC.action_type is ActionType.HOLD_INVOICE
    assert hold.SPEC.writes_erpnext is True
    assert hold.SPEC.requires_confirmation is False


def test_hold_precheck_ok_captures_before_fields_and_total() -> None:
    result = hold.SPEC.precheck(
        erp_with(), ctx(ActionType.HOLD_INVOICE, INVOICE, reason="dup check")
    )
    assert result.ok is True
    assert result.reason_code == "OK"
    assert result.modified == MODIFIED
    assert result.total_eur == Decimal("1200.50")
    assert dict(result.before) == {"on_hold": 0, "hold_comment": None, "modified": MODIFIED}


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"docstatus": 0}, "NOT_SUBMITTED"),
        ({"is_return": 1}, "IS_RETURN"),
        ({"outstanding_amount": "0"}, "NOTHING_OUTSTANDING"),
        ({"on_hold": 1, "hold_comment": "old"}, "ALREADY_HELD"),
    ],
)
def test_hold_precheck_refusals(overrides: dict[str, object], code: str) -> None:
    result = hold.SPEC.precheck(
        erp_with(**overrides), ctx(ActionType.HOLD_INVOICE, INVOICE, reason="dup check")
    )
    assert result.ok is False
    assert result.reason_code == code


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_hold_needs_a_reason(reason: str | None) -> None:
    result = hold.SPEC.precheck(erp_with(), ctx(ActionType.HOLD_INVOICE, INVOICE, reason=reason))
    assert result.ok is False
    assert result.reason_code == "NO_REASON"


def test_hold_precheck_refuses_a_missing_invoice() -> None:
    with pytest.raises(ErpRefused):
        hold.SPEC.precheck(FakeErp(), ctx(ActionType.HOLD_INVOICE, INVOICE, reason="x"))


def test_hold_execute_sends_block_invoice_with_the_comment_only() -> None:
    erp = erp_with()
    hold.SPEC.execute(erp, ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check"))
    block = erp.calls[0]
    assert block["kind"] == "run_doc_method"
    assert block["doctype"] == "Purchase Invoice"
    assert block["name"] == INVOICE
    assert block["method"] == "block_invoice"
    assert block["args"] == {"hold_comment": "duplicate check"}
    assert "release_date" not in block["args"]
    assert block["on_behalf_of"] == PERSON
    assert block["action_id"] == ACTION


def test_hold_execute_then_adds_the_control_tower_comment() -> None:
    erp = erp_with()
    hold.SPEC.execute(erp, ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check"))
    assert [call["kind"] for call in erp.calls] == ["run_doc_method", "add_comment"]
    comment = erp.calls[1]
    assert comment["text"] == (
        f"Control Tower action {ACTION[:8]} by {PERSON}: held for duplicate check "
        f"(scenario date {SCENARIO_TS})"
    )
    assert comment["doctype"] == "Purchase Invoice"
    assert comment["name"] == INVOICE


REAL_ID = "act.ct.39d119eaa3b2446cba80b1714d653cfe"


def test_the_comments_name_a_real_action_id_by_its_uuid_not_its_prefix() -> None:
    # A real id starts "act.ct."; its first 8 characters would name almost nothing ("act.ct.3").
    real = replace(
        ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check"), action_id=REAL_ID
    )
    erp = erp_with()
    hold.SPEC.execute(erp, real)
    assert erp.calls[1]["text"].startswith("Control Tower action 39d119ea by ")
    assert release._comment(real, "released").startswith("Control Tower action 39d119ea by ")


def test_hold_comment_says_n_a_when_there_is_no_scenario_date() -> None:
    erp = erp_with()
    hold.SPEC.execute(
        erp, ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check", scenario_ts=None)
    )
    assert "(scenario date n/a)" in erp.calls[1]["text"]


def test_hold_lookup_done_matches_the_hold_and_the_reason() -> None:
    action = ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check")
    assert (
        hold.SPEC.lookup_done(erp_with(on_hold=1, hold_comment="duplicate check"), action) is True
    )
    assert hold.SPEC.lookup_done(erp_with(on_hold=0), action) is False
    assert hold.SPEC.lookup_done(erp_with(on_hold=1, hold_comment="other"), action) is False


def test_hold_undo_is_release_with_the_saved_comment() -> None:
    action_type, params = hold.SPEC.undo(
        ctx(ActionType.HOLD_INVOICE, INVOICE, reason="x"), {"on_hold": 0, "hold_comment": None}
    )
    assert action_type is ActionType.RELEASE_INVOICE
    assert params == {"saved_comment": None}


# --- release_invoice -----------------------------------------------------------------------------


def test_release_spec_identity() -> None:
    assert release.SPEC.action_type is ActionType.RELEASE_INVOICE
    assert release.SPEC.writes_erpnext is True
    assert release.SPEC.requires_confirmation is False


def test_release_precheck_ok_when_held_and_submitted() -> None:
    erp = erp_with(on_hold=1, hold_comment="duplicate check")
    result = release.SPEC.precheck(erp, ctx(ActionType.RELEASE_INVOICE, INVOICE))
    assert result.ok is True
    assert result.reason_code == "OK"
    assert dict(result.before) == {
        "on_hold": 1,
        "hold_comment": "duplicate check",
        "modified": MODIFIED,
    }
    assert result.total_eur == Decimal("1200.50")


def test_release_refuses_a_draft_invoice() -> None:
    result = release.SPEC.precheck(
        erp_with(docstatus=0, on_hold=1), ctx(ActionType.RELEASE_INVOICE, INVOICE)
    )
    assert (result.ok, result.reason_code) == (False, "NOT_SUBMITTED")


def test_release_refuses_an_invoice_that_is_not_held() -> None:
    result = release.SPEC.precheck(erp_with(on_hold=0), ctx(ActionType.RELEASE_INVOICE, INVOICE))
    assert (result.ok, result.reason_code) == (False, "NOT_HELD")


def test_release_execute_unblocks_and_comments() -> None:
    erp = erp_with(on_hold=1, hold_comment="duplicate check")
    release.SPEC.execute(erp, ctx(ActionType.RELEASE_INVOICE, INVOICE))
    unblock = erp.calls[0]
    assert unblock["kind"] == "run_doc_method"
    assert unblock["method"] == "unblock_invoice"
    assert unblock["args"] == {}
    assert erp.calls[1]["kind"] == "add_comment"
    assert erp.calls[1]["text"].startswith(
        f"Control Tower action {ACTION[:8]} by {PERSON}: released"
    )
    assert f"(scenario date {SCENARIO_TS})" in erp.calls[1]["text"]


def test_release_lookup_done_when_no_longer_held() -> None:
    action = ctx(ActionType.RELEASE_INVOICE, INVOICE)
    assert release.SPEC.lookup_done(erp_with(on_hold=0), action) is True
    assert release.SPEC.lookup_done(erp_with(on_hold=1), action) is False


def test_release_undo_holds_again_with_the_saved_comment() -> None:
    action_type, params = release.SPEC.undo(
        ctx(ActionType.RELEASE_INVOICE, INVOICE),
        {"on_hold": 1, "hold_comment": "duplicate check", "modified": MODIFIED},
    )
    assert action_type is ActionType.HOLD_INVOICE
    assert params == {"reason": "duplicate check"}


# --- C1: the Comment is a best-effort secondary of the hold and the release -----------------------


def test_a_failed_comment_after_the_hold_is_recorded_and_the_hold_is_not_resent() -> None:
    erp = erp_with()
    erp.failures["add_comment"] = ErpRefused("ERP_REFUSED", 403)
    summary = hold.SPEC.execute(
        erp, ctx(ActionType.HOLD_INVOICE, INVOICE, reason="duplicate check")
    )
    assert summary == {
        "method": "block_invoice",
        "comment_added": False,
        "secondary_failed": "Comment",
    }
    assert [call["kind"] for call in erp.calls] == ["run_doc_method", "add_comment"]
