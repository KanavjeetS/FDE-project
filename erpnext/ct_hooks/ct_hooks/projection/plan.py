"""The ERPNext documents of the projection, as plain dictionaries (task 3.19, spec section 8.2).

Pure: no frappe import, so the host tests check every field. run.py applies these dictionaries
(insert, submit) and the overrides (posting time, custom fields, quantities). Times are UTC: the
posting date and time of a document are the scenario time, and `ct_scenario_ts` keeps it with
microseconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from ct_hooks.projection.input import GoodsReceipt, Invoice, Payment, PurchaseOrder

CURRENCY: Final[str] = "EUR"
UOM: Final[str] = "Nos"
NO_ITEM_KEY: Final[str] = "mat.none"  # the item of invoices without a PO (the input has no item)
DOCTYPE_OF_PREFIX: Final[dict[str, str]] = {
    "po": "Purchase Order",
    "gr": "Purchase Receipt",
    "inv": "Purchase Invoice",
    "pay": "Payment Entry",
}

Overrides = dict[str, Any]


class PlanError(ValueError):
    """A document cannot be planned: a master it names is missing from the input."""


@dataclass(frozen=True)
class Context:
    """What the plan needs from the input and the company: names, not keys."""

    company: str
    abbr: str
    cash_account: str
    suppliers: dict[str, str] = field(default_factory=dict)  # supplier key -> supplier name
    items: dict[str, str] = field(default_factory=dict)  # item key -> item code

    @property
    def warehouse(self) -> str:
        return f"Stores - {self.abbr}"

    def supplier_name(self, key: str) -> str:
        if key not in self.suppliers:
            raise PlanError(f"supplier {key} has no ERPNext name in the input")
        return self.suppliers[key]

    def item_code(self, key: str) -> str:
        if key not in self.items:
            raise PlanError(f"item {key} has no ERPNext code in the input")
        return self.items[key]


def _naive_utc(ts: datetime) -> datetime:
    if ts.tzinfo is not None:
        return ts.astimezone(UTC).replace(tzinfo=None)
    return ts


def scenario_ts(ts: datetime) -> str:
    """The custom field ct_scenario_ts: `YYYY-MM-DD HH:MM:SS.ffffff`, UTC."""
    return _naive_utc(ts).strftime("%Y-%m-%d %H:%M:%S.%f")


def posting(ts: datetime) -> tuple[str, str]:
    """The posting date and posting time of a document, UTC (set with set_posting_time)."""
    moment = _naive_utc(ts)
    return moment.strftime("%Y-%m-%d"), moment.strftime("%H:%M:%S.%f")


def reference_of(key: str) -> str:
    """The reference of a payment: the event id in `pay.<source>.<event id>`, else the whole key."""
    parts = key.split(".", 2)
    return parts[2] if len(parts) == 3 else key


def _money(value: Decimal) -> str:
    return str(value)


def _posting_overrides(ts: datetime) -> Overrides:
    date, time = posting(ts)
    return {"posting_date": date, "posting_time": time, "set_posting_time": 1}


def po_doc(rec: PurchaseOrder, ctx: Context) -> Overrides:
    """A submitted-to-be Purchase Order: header, then one row per PO item with its own key."""
    return {
        "doctype": "Purchase Order",
        "company": ctx.company,
        "supplier": ctx.supplier_name(rec.supplier),
        "transaction_date": rec.date.isoformat(),
        "schedule_date": max(item.schedule_date for item in rec.items).isoformat(),
        "currency": CURRENCY,
        "conversion_rate": 1,
        "set_warehouse": ctx.warehouse,
        "ct_scenario_ts": scenario_ts(rec.ts),
        "ct_source_key": rec.key,
        "items": [
            {
                "item_code": ctx.item_code(item.item),
                "qty": _money(item.qty),
                "rate": _money(item.rate),
                "uom": UOM,
                "stock_uom": UOM,
                "conversion_factor": 1,
                "warehouse": ctx.warehouse,
                "schedule_date": item.schedule_date.isoformat(),
                "ct_source_key": item.key,
            }
            for item in rec.items
        ],
    }


def pr_overrides(rec: GoodsReceipt) -> Overrides:
    """Header fields of a Purchase Receipt made from a PO: the event time and the source key."""
    return {
        **_posting_overrides(rec.ts),
        "ct_scenario_ts": scenario_ts(rec.ts),
        "ct_source_key": rec.key,
    }


def pr_item_overrides(rec: GoodsReceipt) -> Overrides:
    """The receipt row: the whole quantity is received at the PO rate."""
    return {"qty": _money(rec.qty), "received_qty": _money(rec.qty), "rate": _money(rec.rate)}


def pi_overrides(rec: Invoice) -> Overrides:
    """Header fields of a Purchase Invoice: the supplier number, the dates, no stock movement."""
    date, _ = posting(rec.ts)
    return {
        **_posting_overrides(rec.ts),
        "bill_no": rec.bill_no,
        "bill_date": date,
        "due_date": rec.due_date.isoformat(),
        "update_stock": 0,
        "ct_scenario_ts": scenario_ts(rec.ts),
        "ct_source_key": rec.key,
    }


def pi_item_overrides(rec: Invoice) -> Overrides:
    return {"qty": _money(rec.qty), "rate": _money(rec.rate)}


def pi_standalone_doc(rec: Invoice, ctx: Context) -> Overrides:
    """An invoice dated before its PO (R4): no PO link anywhere, on the placeholder item."""
    if NO_ITEM_KEY not in ctx.items:
        raise PlanError(f"item {NO_ITEM_KEY} is missing: a standalone invoice needs it")
    return {
        "doctype": "Purchase Invoice",
        "company": ctx.company,
        "supplier": ctx.supplier_name(rec.supplier),
        "currency": CURRENCY,
        "conversion_rate": 1,
        **pi_overrides(rec),
        "items": [
            {
                "item_code": ctx.item_code(NO_ITEM_KEY),
                "uom": UOM,
                "stock_uom": UOM,
                "conversion_factor": 1,
                **pi_item_overrides(rec),
            }
        ],
    }


def pe_overrides(rec: Payment, ctx: Context) -> Overrides:
    """Header fields of a Payment Entry against an invoice: reference, cash account, amounts."""
    date, _ = posting(rec.ts)
    return {
        **_posting_overrides(rec.ts),
        "reference_no": reference_of(rec.key),
        "reference_date": date,
        "paid_from": ctx.cash_account,
        "paid_amount": _money(rec.amount),
        "received_amount": _money(rec.amount),
        "ct_scenario_ts": scenario_ts(rec.ts),
        "ct_source_key": rec.key,
    }
