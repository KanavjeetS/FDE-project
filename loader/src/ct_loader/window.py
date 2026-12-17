"""Window rules: which document reaches ERPNext (Phase 3, task 3.17; spec §5.1).

Pure and shared by the sampler (`sample.py`) and the projection (`project.py`), so the manifest and
the projection cannot disagree. Rules, first match wins:

  ts_quality != 'OK'            -> bad_ts
  ts outside [FY_FROM, FY_TO)   -> outside_fy
  ts >= cutover                 -> after_cutover (the live window: the document is still to come)
  parent not included           -> parent_skipped
  GR or payment dated before its parent's date -> before_po
  qty or amount <= 0            -> nonpositive
  invoice CANCELLED             -> cancelled
  payment with no remaining     -> overpaid

An invoice dated before its PO is included with po_link=False (R4). A payment is included with
amount = min(amount, remaining).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final, Literal

FY_FROM: Final = datetime(2017, 1, 1, tzinfo=UTC)  # FY 2017-2019 exist in ERPNext (§7)
FY_TO: Final = datetime(2020, 1, 1, tzinfo=UTC)  # exclusive

Reason = Literal[
    "ok",
    "after_cutover",
    "outside_fy",
    "bad_ts",
    "before_po",
    "nonpositive",
    "cancelled",
    "parent_skipped",
    "overpaid",
]


@dataclass(frozen=True)
class Decision:
    include: bool
    reason: Reason
    po_link: bool = True
    qty: int | None = None
    rate: Decimal | None = None
    amount: Decimal | None = None


def _day(ts: datetime) -> date:
    return ts.astimezone(UTC).date()


def _window_reason(ts: datetime, ts_quality: str, cutover: datetime) -> Reason | None:
    """The three checks every document shares, in order."""
    if ts_quality != "OK":
        return "bad_ts"
    if not FY_FROM <= ts < FY_TO:
        return "outside_fy"
    if ts >= cutover:
        return "after_cutover"
    return None


def decide_po(ts: datetime, ts_quality: str, cutover: datetime) -> Decision:
    reason = _window_reason(ts, ts_quality, cutover)
    if reason is not None:
        return Decision(include=False, reason=reason)
    return Decision(include=True, reason="ok")


def decide_gr(
    ts: datetime,
    ts_quality: str,
    qty: int | None,
    po_date: date,
    po_included: bool,
    cutover: datetime,
) -> Decision:
    reason = _window_reason(ts, ts_quality, cutover)
    if reason is None and not po_included:
        reason = "parent_skipped"
    if reason is None and _day(ts) < po_date:
        reason = "before_po"
    if reason is None and (qty is None or qty <= 0):
        reason = "nonpositive"
    if reason is not None:
        return Decision(include=False, reason=reason)
    return Decision(include=True, reason="ok", qty=qty)


def decide_inv(
    ts: datetime,
    ts_quality: str,
    status: str,
    amount: Decimal,
    item_qty: int,
    po_date: date,
    po_included: bool,
    cutover: datetime,
) -> Decision:
    reason = _window_reason(ts, ts_quality, cutover)
    if reason is None and not po_included:
        reason = "parent_skipped"
    if reason is None and (amount <= 0 or item_qty <= 0):
        reason = "nonpositive"
    if reason is None and status == "CANCELLED":
        reason = "cancelled"
    if reason is not None:
        return Decision(include=False, reason=reason)
    qty, rate = invoice_qty_rate(amount, item_qty)
    # R4: an invoice dated before its PO is projected without the PO link (DESIGN §5).
    return Decision(
        include=True,
        reason="ok",
        po_link=_day(ts) >= po_date,
        qty=qty,
        rate=rate,
        amount=amount,
    )


def decide_pay(
    ts: datetime,
    ts_quality: str,
    amount: Decimal,
    inv_included: bool,
    inv_ts: datetime,
    remaining: Decimal,
    cutover: datetime,
) -> Decision:
    reason = _window_reason(ts, ts_quality, cutover)
    if reason is None and not inv_included:
        reason = "parent_skipped"
    if reason is None and _day(ts) < _day(inv_ts):
        reason = "before_po"
    if reason is None and amount <= 0:
        reason = "nonpositive"
    if reason is None and remaining <= 0:
        reason = "overpaid"
    if reason is not None:
        return Decision(include=False, reason=reason)
    return Decision(include=True, reason="ok", amount=min(amount, remaining))


def invoice_qty_rate(amount: Decimal, item_qty: int) -> tuple[int, Decimal]:
    """(item_qty, amount / item_qty) when the amount in cents divides evenly, else (1, amount)."""
    cents = int(amount * 100)
    if cents % item_qty == 0:
        return item_qty, amount / item_qty
    return 1, amount
