"""The lead-time dataset (Phase 4, task 4.11; PHASE_4_PLAN section 3.13).

The population comes from leadtime_dataset.sql. Everything else is decided here: the target
lead_days, the four exclusion reasons (counted once each, in the order of classify), the value band,
the month and the supplier history (sup_n_prior, sup_median_prior). The history is one pass in
(time, kind, item) order with a sorted list of leads per supplier. Each query sees only the receipts
strictly before its own order time, so every feature is known at c_at (no leakage).

A history receipt is any population item whose first goods receipt is OK and not before its order.
Receipts beyond the horizon still count: they are observed facts known by then. Rows are sorted by
item_id; canonical_rows() writes lead_days with four places, since canonical() rounds money to two.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, cast

import psycopg

from ct_logic import features
from ct_logic.canon import canonical, sha256_text
from ct_logic.declare import GOODS_RECEIPT

Conn = psycopg.Connection[Any]

HORIZON_DAYS: Final = 180
HORIZON: Final = timedelta(days=HORIZON_DAYS)
EARLIEST_CREATE: Final = datetime(2018, 1, 1, tzinfo=UTC)
REASONS: Final[tuple[str, ...]] = ("censored", "gr_before_po", "bad_ts", "no_follow_up")
_QUANTUM: Final = Decimal("0.0001")
_DAY_MICROS: Final = 86_400 * 10**6
_BAND_EDGES: Final[tuple[Decimal, ...]] = (
    Decimal(100),
    Decimal(1000),
    Decimal(10000),
    Decimal(100000),
)


@dataclass(frozen=True)
class Item:
    """One population row: feat.item_facts joined to the PO and the first goods receipt event."""

    item_id: str
    supplier_id: str
    flow_type: str
    spend_area: str | None
    doc_type: str
    net_value_eur: Decimal
    promised_date: date | None
    c_at: datetime
    gr_first_at: datetime | None
    gr_ev_tsq: str | None


@dataclass(frozen=True)
class Prior:
    """The supplier history known at an item's order time."""

    n: int
    median: Decimal | None


@dataclass(frozen=True)
class Dataset:
    rows: list[dict[str, object]]
    excluded: dict[str, int]  # every reason in REASONS, zero when it did not occur
    considered: int


def lead_days(c_at: datetime, gr_at: datetime) -> Decimal:
    """(gr - c) in days, four places, half-up. Integer microseconds, no float."""
    delta = gr_at - c_at
    micros = (delta.days * 86_400 + delta.seconds) * 10**6 + delta.microseconds
    return (Decimal(micros) / Decimal(_DAY_MICROS)).quantize(_QUANTUM, rounding=ROUND_HALF_UP)


def value_band(value: Decimal) -> int:
    """0: < 100, 1: < 1k, 2: < 10k, 3: < 100k, 4: 100k and more (EUR)."""
    for band, edge in enumerate(_BAND_EDGES):
        if value < edge:
            return band
    return len(_BAND_EDGES)


def classify(item: Item, data_end: datetime) -> str:
    """'ok' for a target row, else the one exclusion reason. The first matching check wins."""
    if item.c_at + HORIZON > data_end:
        return "no_follow_up"
    if item.gr_first_at is not None and item.gr_ev_tsq != "OK":
        return "bad_ts"
    if item.gr_first_at is None:
        return "censored"
    gap = item.gr_first_at - item.c_at
    if gap > HORIZON:
        return "censored"
    if gap < timedelta(0):
        return "gr_before_po"
    return "ok"


def _history_receipt(item: Item) -> tuple[datetime, Decimal] | None:
    """(receipt time, lead) of an item whose receipt can count as history, else None."""
    if item.gr_first_at is None or item.gr_ev_tsq != "OK":
        return None
    if item.gr_first_at < item.c_at:
        return None
    return item.gr_first_at, lead_days(item.c_at, item.gr_first_at)


def _median(leads: list[Decimal]) -> Decimal | None:
    count = len(leads)
    if count == 0:
        return None
    middle = count // 2
    if count % 2:
        return leads[middle].quantize(_QUANTUM, rounding=ROUND_HALF_UP)
    return ((leads[middle - 1] + leads[middle]) / 2).quantize(_QUANTUM, rounding=ROUND_HALF_UP)


def prior_history(items: Sequence[Item]) -> dict[str, Prior]:
    """Each item's supplier history: the receipts strictly before its order, for every item."""
    events: list[tuple[datetime, int, str, str, Decimal | None]] = []
    for item in items:
        events.append((item.c_at, 0, item.item_id, item.supplier_id, None))
        receipt = _history_receipt(item)
        if receipt is not None:
            events.append((receipt[0], 1, item.item_id, item.supplier_id, receipt[1]))
    # Orders sort before receipts at the same instant, so a same-day receipt is not prior (strict).
    events.sort(key=lambda event: (event[0], event[1], event[2]))
    leads: dict[str, list[Decimal]] = {}
    result: dict[str, Prior] = {}
    for _, kind, item_id, supplier_id, lead in events:
        supplier_leads = leads.setdefault(supplier_id, [])
        if kind == 0:
            result[item_id] = Prior(n=len(supplier_leads), median=_median(supplier_leads))
        elif lead is not None:
            bisect.insort(supplier_leads, lead)
    return result


def build(items: Sequence[Item], data_end: datetime) -> Dataset:
    """The dataset of the population: target rows plus the exclusion count per reason."""
    priors = prior_history(items)
    excluded = dict.fromkeys(REASONS, 0)
    rows: list[dict[str, object]] = []
    for item in sorted(items, key=lambda entry: entry.item_id):
        reason = classify(item, data_end)
        gr_at = item.gr_first_at
        if reason != "ok" or gr_at is None:
            excluded[reason] += 1
            continue
        prior = priors[item.item_id]
        rows.append(
            {
                "item_id": item.item_id,
                "supplier_id": item.supplier_id,
                "c_at": item.c_at,
                "gr_first_at": gr_at,
                "promised_date": item.promised_date,
                "month": item.c_at.astimezone(UTC).month,
                "spend_area": item.spend_area,
                "flow_type": item.flow_type,
                "doc_type": item.doc_type,
                "value_band": value_band(item.net_value_eur),
                "sup_n_prior": prior.n,
                "sup_median_prior": prior.median,
                "lead_days": lead_days(item.c_at, gr_at),
            }
        )
    return Dataset(rows=rows, excluded=excluded, considered=len(items))


def _hashable(row: Mapping[str, object]) -> dict[str, object]:
    """Decimals as text with their own places, so canonical() keeps the four places of lead_days."""
    return {
        key: (format(value, "f") if isinstance(value, Decimal) else value)
        for key, value in row.items()
    }


def canonical_rows(rows: Sequence[Mapping[str, object]]) -> str:
    return canonical([_hashable(row) for row in rows])


def dataset_sha256(rows: Sequence[Mapping[str, object]]) -> str:
    return sha256_text(canonical_rows(rows))


def params(activities: Mapping[str, Sequence[str]]) -> dict[str, object]:
    """The parameters of leadtime_dataset.sql."""
    cancel = features.activity_params(activities, roles=("cancel",))
    return {
        **cancel,
        "goods_receipt": GOODS_RECEIPT,
        "earliest": EARLIEST_CREATE,
    }


def _text_or_none(value: object) -> str | None:
    return None if value is None else str(value)


def item_from_row(row: Mapping[str, object]) -> Item:
    """One row of leadtime_dataset.sql as an Item."""
    promised = row["promised_date"]
    gr_at = row["gr_first_at"]
    return Item(
        item_id=str(row["item_id"]),
        supplier_id=str(row["supplier_id"]),
        flow_type=str(row["flow_type"]),
        spend_area=_text_or_none(row["spend_area"]),
        doc_type=str(row["doc_type"]),
        net_value_eur=cast(Decimal, row["net_value_eur"]),
        promised_date=cast(date | None, promised),
        c_at=cast(datetime, row["c_at"]),
        gr_first_at=cast(datetime | None, gr_at),
        gr_ev_tsq=_text_or_none(row["gr_ev_tsq"]),
    )


def load(conn: Conn, activities: Mapping[str, Sequence[str]], data_end: datetime) -> Dataset:
    """Stream the population of leadtime_dataset.sql and build the dataset. Read-only.

    feat.item_facts must be built first (features.ensure_item_facts); data_end is its data_end.
    """
    items = [
        item_from_row(row)
        for row in features.stream(conn, "leadtime_dataset.sql", params(activities))
    ]
    return build(items, data_end)


__all__ = [
    "EARLIEST_CREATE",
    "HORIZON",
    "HORIZON_DAYS",
    "REASONS",
    "Dataset",
    "Item",
    "Prior",
    "build",
    "canonical_rows",
    "classify",
    "dataset_sha256",
    "item_from_row",
    "lead_days",
    "load",
    "params",
    "prior_history",
    "value_band",
]
