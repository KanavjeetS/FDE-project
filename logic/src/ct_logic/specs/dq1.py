"""DQ1 data quality (PHASE_4_PLAN section 3.10).

Two kinds of row come from dq1_quality.sql. EVENT_TS: a purchase order item with a process event
whose timestamp is pre-2018, in the future or tied (subject: the item). REUSED_ID: a simulated
source invoice id shared by more than one invoice (subject: the invoice). Visibility of an event
timestamp is decided here at as_of (L3). The worst visible quality wins: PRE_2018, then FUTURE,
then TIED.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Final

from ct_logic.specs._common import (
    as_amount,
    as_int,
    as_list,
    as_text,
    as_when,
)
from ct_logic.types import Candidate, RunContext

_QUALITY_ORDER: Final = (
    ("PRE_2018", "pre2018_first_at"),
    ("FUTURE", "future_first_at"),
    ("TIED", "tied_first_at"),
)


class _DQ1:
    rule_id: Final = "DQ1"
    subject_type: Final = "po_item"
    sql_file: Final = "dq1_quality.sql"

    def params(self, ctx: RunContext) -> dict[str, object]:
        return {"as_of": ctx.as_of}

    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate:
        kind = as_text(row["kind"])
        if kind == "REUSED_ID":
            return _reused(row)
        if kind != "EVENT_TS":
            raise ValueError(f"unknown DQ1 row kind {kind!r}")
        return _event(row, ctx)


def _worst(row: Mapping[str, object], as_of: datetime) -> tuple[str, datetime | None]:
    """The worst quality visible at as_of and its first time; ('', None) when none is visible."""
    for quality, column in _QUALITY_ORDER:
        when = as_when(row[column])
        if when is not None and when <= as_of:
            return quality, when
    return "", None


def _event(row: Mapping[str, object], ctx: RunContext) -> Candidate:
    quality, when = _worst(row, ctx.as_of)
    item_id = as_text(row["item_id"])
    event_ids = as_list(row["bad_event_ids"])
    return Candidate(
        rule_id="DQ1",
        subject_type="po_item",
        subject_key=item_id,
        item_id=item_id,
        po_id=as_text(row["po_id"]),
        supplier_id=as_text(row["supplier_id"]),
        inputs={"kind": "EVENT_TS", "worst_quality": quality},
        features={"worst_quality": quality},
        feature_sources={"worst_quality": ("process_event", "ts_quality")},
        evidence={"event_ids": event_ids, "event_count": as_int(row["bad_event_count"])},
        evidence_at=when,
        value_at_risk_eur=as_amount(row["net_value_eur"]),
        recommended_action=None,
        recommended_target=None,
    )


def _reused(row: Mapping[str, object]) -> Candidate:
    source_id = as_text(row["source_id"])
    return Candidate(
        rule_id="DQ1",
        subject_type="invoice",
        subject_key=as_text(row["invoice_id"]),
        item_id=as_text(row["item_id"]),
        po_id=as_text(row["po_id"]),
        supplier_id=as_text(row["supplier_id"]),
        inputs={"kind": "REUSED_ID", "worst_quality": ""},
        features={"source_id": source_id},
        feature_sources={"source_id": ("invoice", "_src_record_id")},
        evidence={"source_id": source_id},
        evidence_at=as_when(row["posted_at"]),
        value_at_risk_eur=as_amount(row["amount_eur"]),
        recommended_action=None,
        recommended_target=None,
    )


SPEC = _DQ1()
