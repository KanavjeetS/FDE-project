"""Window rules for the sampler and the projection (Phase 3, task 3.17; spec §5.1).

Pure functions, no database. One test per reason, the first-match order, the R4 branch, the payment
allocation, both invoice_qty_rate branches, and the cutover instant itself.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from ct_loader.window import (
    FY_FROM,
    FY_TO,
    Decision,
    decide_gr,
    decide_inv,
    decide_pay,
    decide_po,
    invoice_qty_rate,
)

CUTOVER = datetime(2019, 6, 1, 0, 0, 0, tzinfo=UTC)
IN_FY = datetime(2018, 5, 10, 12, 0, 0, tzinfo=UTC)
PO_DATE = date(2018, 5, 1)


def _gr(**overrides: object) -> Decision:
    args: dict[str, object] = {
        "ts": IN_FY,
        "ts_quality": "OK",
        "qty": 5,
        "po_date": PO_DATE,
        "po_included": True,
        "cutover": CUTOVER,
    }
    args.update(overrides)
    return decide_gr(**args)  # type: ignore[arg-type]


def _inv(**overrides: object) -> Decision:
    args: dict[str, object] = {
        "ts": IN_FY,
        "ts_quality": "OK",
        "status": "OPEN",
        "amount": Decimal("100.00"),
        "item_qty": 4,
        "po_date": PO_DATE,
        "po_included": True,
        "cutover": CUTOVER,
    }
    args.update(overrides)
    return decide_inv(**args)  # type: ignore[arg-type]


def _pay(**overrides: object) -> Decision:
    args: dict[str, object] = {
        "ts": IN_FY,
        "ts_quality": "OK",
        "amount": Decimal("100.00"),
        "inv_included": True,
        "inv_ts": IN_FY - timedelta(days=5),
        "remaining": Decimal("500.00"),
        "cutover": CUTOVER,
    }
    args.update(overrides)
    return decide_pay(**args)  # type: ignore[arg-type]


# -- constants -------------------------------------------------------------------------------------


def test_fy_bounds_are_utc_and_fy_to_is_exclusive() -> None:
    assert datetime(2017, 1, 1, tzinfo=UTC) == FY_FROM
    assert datetime(2020, 1, 1, tzinfo=UTC) == FY_TO


# -- ok path ---------------------------------------------------------------------------------------


def test_po_inside_window_is_included() -> None:
    decision = decide_po(IN_FY, "OK", CUTOVER)
    assert decision == Decision(include=True, reason="ok", po_link=True)


def test_gr_inside_window_is_included_with_qty() -> None:
    decision = _gr()
    assert decision.include is True
    assert decision.reason == "ok"
    assert decision.qty == 5


def test_gr_on_the_po_date_is_not_before_po() -> None:
    same_day = datetime(2018, 5, 1, 0, 0, 0, tzinfo=UTC)
    assert _gr(ts=same_day).reason == "ok"


# -- bad_ts ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("quality", ["DATE", "TIE", "ok", ""])
def test_bad_ts_for_any_quality_other_than_ok(quality: str) -> None:
    assert decide_po(IN_FY, quality, CUTOVER).reason == "bad_ts"
    assert _gr(ts_quality=quality).reason == "bad_ts"
    assert _inv(ts_quality=quality).reason == "bad_ts"
    assert _pay(ts_quality=quality).reason == "bad_ts"


# -- outside_fy ------------------------------------------------------------------------------------


def test_outside_fy_before_the_window() -> None:
    before = datetime(2016, 12, 31, 23, 59, 59, tzinfo=UTC)
    assert decide_po(before, "OK", CUTOVER) == Decision(include=False, reason="outside_fy")


def test_outside_fy_at_the_exclusive_end() -> None:
    assert decide_po(FY_TO, "OK", CUTOVER).reason == "outside_fy"


def test_first_day_of_the_window_is_inside() -> None:
    assert decide_po(FY_FROM, "OK", CUTOVER).reason == "ok"


# -- after_cutover ---------------------------------------------------------------------------------


def test_cutover_instant_itself_is_after_cutover() -> None:
    decision = decide_po(CUTOVER, "OK", CUTOVER)
    assert decision == Decision(include=False, reason="after_cutover")


def test_one_microsecond_before_cutover_is_inside() -> None:
    just_before = CUTOVER - timedelta(microseconds=1)
    assert decide_po(just_before, "OK", CUTOVER).reason == "ok"


def test_after_cutover_applies_to_gr_inv_and_pay() -> None:
    assert _gr(ts=CUTOVER).reason == "after_cutover"
    assert _inv(ts=CUTOVER).reason == "after_cutover"
    assert _pay(ts=CUTOVER).reason == "after_cutover"


# -- parent_skipped --------------------------------------------------------------------------------


def test_gr_with_skipped_po_is_parent_skipped() -> None:
    assert _gr(po_included=False).reason == "parent_skipped"


def test_invoice_with_skipped_po_is_parent_skipped() -> None:
    assert _inv(po_included=False).reason == "parent_skipped"


def test_payment_with_skipped_invoice_is_parent_skipped() -> None:
    assert _pay(inv_included=False).reason == "parent_skipped"


# -- before_po -------------------------------------------------------------------------------------


def test_gr_dated_before_its_po_is_before_po() -> None:
    day_before = datetime(2018, 4, 30, 23, 0, 0, tzinfo=UTC)
    decision = _gr(ts=day_before)
    assert decision == Decision(include=False, reason="before_po")


def test_payment_dated_before_its_invoice_is_before_po() -> None:
    before_invoice = IN_FY - timedelta(days=6)
    assert _pay(ts=before_invoice, inv_ts=IN_FY - timedelta(days=5)).reason == "before_po"


# -- nonpositive -----------------------------------------------------------------------------------


@pytest.mark.parametrize("qty", [0, -1, None])
def test_gr_without_positive_qty_is_nonpositive(qty: int | None) -> None:
    assert _gr(qty=qty).reason == "nonpositive"


def test_invoice_with_nonpositive_amount_is_nonpositive() -> None:
    assert _inv(amount=Decimal("0")).reason == "nonpositive"
    assert _inv(amount=Decimal("-0.01")).reason == "nonpositive"


def test_invoice_with_nonpositive_item_qty_is_nonpositive() -> None:
    assert _inv(item_qty=0).reason == "nonpositive"


def test_payment_with_nonpositive_amount_is_nonpositive() -> None:
    assert _pay(amount=Decimal("0")).reason == "nonpositive"


# -- cancelled -------------------------------------------------------------------------------------


def test_cancelled_invoice() -> None:
    assert _inv(status="CANCELLED") == Decision(include=False, reason="cancelled")


def test_non_cancelled_invoice_status_is_not_cancelled() -> None:
    assert _inv(status="OPEN").reason == "ok"


# -- overpaid and the payment allocation -----------------------------------------------------------


def test_payment_is_capped_at_remaining() -> None:
    decision = _pay(amount=Decimal("100.00"), remaining=Decimal("60.00"))
    assert decision.include is True
    assert decision.amount == Decimal("60.00")


def test_payment_below_remaining_keeps_its_amount() -> None:
    decision = _pay(amount=Decimal("50.00"), remaining=Decimal("60.00"))
    assert decision.amount == Decimal("50.00")


@pytest.mark.parametrize("remaining", [Decimal("0"), Decimal("-3.00")])
def test_payment_with_no_remaining_is_overpaid(remaining: Decimal) -> None:
    assert _pay(remaining=remaining) == Decision(include=False, reason="overpaid")


# -- first-match order -----------------------------------------------------------------------------


def test_bad_ts_wins_over_outside_fy_and_after_cutover() -> None:
    late_and_bad = datetime(2021, 1, 1, tzinfo=UTC)
    assert decide_po(late_and_bad, "TIE", CUTOVER).reason == "bad_ts"


def test_outside_fy_wins_over_after_cutover() -> None:
    assert decide_po(FY_TO, "OK", CUTOVER).reason == "outside_fy"


def test_after_cutover_wins_over_parent_skipped() -> None:
    assert _gr(ts=CUTOVER, po_included=False).reason == "after_cutover"


def test_parent_skipped_wins_over_before_po() -> None:
    assert _gr(ts=datetime(2018, 4, 1, tzinfo=UTC), po_included=False).reason == "parent_skipped"


def test_before_po_wins_over_nonpositive() -> None:
    assert _gr(ts=datetime(2018, 4, 1, tzinfo=UTC), qty=0).reason == "before_po"


def test_nonpositive_wins_over_cancelled() -> None:
    assert _inv(amount=Decimal("0"), status="CANCELLED").reason == "nonpositive"


# -- R4: invoice before its PO ---------------------------------------------------------------------


def test_invoice_before_po_date_is_included_without_po_link() -> None:
    before_po = datetime(2018, 4, 20, 9, 0, 0, tzinfo=UTC)
    decision = _inv(ts=before_po)
    assert decision.include is True
    assert decision.reason == "ok"
    assert decision.po_link is False


def test_invoice_on_or_after_po_date_keeps_po_link() -> None:
    assert _inv(ts=datetime(2018, 5, 1, tzinfo=UTC)).po_link is True
    assert _inv(ts=IN_FY).po_link is True


def test_invoice_decision_carries_qty_rate_and_amount() -> None:
    decision = _inv(amount=Decimal("100.00"), item_qty=4)
    assert decision.qty == 4
    assert decision.rate == Decimal("25.00")
    assert decision.amount == Decimal("100.00")


# -- invoice_qty_rate ------------------------------------------------------------------------------


def test_invoice_qty_rate_divides_when_cents_divide_evenly() -> None:
    assert invoice_qty_rate(Decimal("100.00"), 4) == (4, Decimal("25.00"))


def test_invoice_qty_rate_falls_back_to_one_unit_otherwise() -> None:
    assert invoice_qty_rate(Decimal("100.00"), 3) == (1, Decimal("100.00"))
