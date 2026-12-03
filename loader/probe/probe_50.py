"""Projection probe (EXECUTION_PLAN risk 4.3-1, PHASE_0_PLAN task 0.13).

THROWAWAY: delete it, or fold it into Phase 3.

Projects the first N purchase orders of the BPI 2019 event log (XES) into a scratch
ERPNext v16 site, to surface validation errors in week 1. It records what the XES
actually contains (attribute names per trace and per event), every master-data and
Purchase Order error, and the documents it created. The main site is never used: the
caller creates and drops a scratch site.

Run inside the ERPNext backend container (docs/RUNBOOK.md, "Projection probe"). The
file is copied into the ct_hooks package for the run, so bench can import it:
    bench --site probe.localhost execute ct_hooks.probe_50.run --kwargs "{'limit': 50}"

The XES file is a local, trusted export from the BPI 2019 dataset, so plain ElementTree
parsing is acceptable here (S314 is suppressed on that line only).
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any

import frappe

COMPANY = "BPI Probe Co"
ABBR = "BPPC"
CURRENCY = "EUR"
ATTRIBUTE_TAGS = {"string", "date", "int", "float", "boolean"}


def _attrs(element: ET.Element) -> dict[str, str]:
    """Direct XES attribute children of an element, as key -> value."""
    out: dict[str, str] = {}
    for child in element:
        key = child.get("key")
        if key is not None and child.tag in ATTRIBUTE_TAGS:
            out[key] = child.get("value", "")
    return out


def read_traces(xes_path: str, limit: int) -> list[dict[str, Any]]:
    """Stream the XES file; return the first `limit` traces, each with attrs and events."""
    traces: list[dict[str, Any]] = []
    for _, element in ET.iterparse(xes_path, events=("end",)):  # noqa: S314 - local trusted file
        if element.tag != "trace":
            continue
        traces.append(
            {
                "attrs": _attrs(element),
                "events": [_attrs(event) for event in element.findall("event")],
            }
        )
        element.clear()
        if len(traces) >= limit:
            break
    return traces


def _number(value: str | None, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def _ensure_company() -> None:
    if not frappe.db.exists("Company", COMPANY):
        frappe.get_doc(
            {
                "doctype": "Company",
                "company_name": COMPANY,
                "abbr": ABBR,
                "default_currency": CURRENCY,
                "country": "Netherlands",
            }
        ).insert(ignore_permissions=True)


def _ensure_fiscal_years(years: set[int]) -> None:
    for year in sorted(years):
        name = f"FY {year}"
        if not frappe.db.exists("Fiscal Year", name):
            frappe.get_doc(
                {
                    "doctype": "Fiscal Year",
                    "year": name,
                    "year_start_date": f"{year}-01-01",
                    "year_end_date": f"{year}-12-31",
                    "companies": [{"company": COMPANY}],
                }
            ).insert(ignore_permissions=True)


def _ensure_supplier(name: str) -> str:
    if not frappe.db.exists("Supplier", name):
        frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": name,
                "supplier_group": "All Supplier Groups",
            }
        ).insert(ignore_permissions=True)
    return name


def _ensure_item(code: str) -> str:
    if not frappe.db.exists("Item", code):
        frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": code,
                "item_name": code,
                "item_group": "All Item Groups",
                "stock_uom": "Nos",
                "is_stock_item": 0,
            }
        ).insert(ignore_permissions=True)
    return code


def _error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:500]


def run(
    xes_path: str = "/tmp/BPI_Challenge_2019.xes",  # noqa: S108 - container scratch path
    limit: int = 50,
    out: str = "/tmp/probe_findings.json",  # noqa: S108 - container scratch path
) -> dict[str, Any]:
    traces = read_traces(xes_path, limit)
    trace_keys: Counter[str] = Counter()
    event_keys: Counter[str] = Counter()
    for trace in traces:
        trace_keys.update(trace["attrs"].keys())
        for event in trace["events"]:
            event_keys.update(event.keys())

    findings: dict[str, Any] = {
        "traces_read": len(traces),
        "trace_attribute_names": dict(trace_keys),
        "event_attribute_names": dict(event_keys),
        "master_data_errors": [],
        "purchase_order_errors": [],
        "created": [],
    }

    try:
        _ensure_company()
        years = {
            int(event["time:timestamp"][:4])
            for trace in traces
            for event in trace["events"]
            if event.get("time:timestamp")
        }
        _ensure_fiscal_years(years or {2018})
        frappe.db.commit()
    except Exception as exc:  # the probe records every failure instead of stopping at the first
        frappe.db.rollback()
        findings["master_data_errors"].append(
            {"step": "company and fiscal years", "error": _error(exc)}
        )

    for trace in traces:
        po_id = trace["attrs"].get("concept:name", "")
        events = trace["events"]
        first_ts = next(
            (e.get("time:timestamp", "") for e in events if e.get("time:timestamp")), ""
        )
        day = first_ts[:10] or "2018-01-01"
        try:
            supplier = _ensure_supplier(trace["attrs"].get("Vendor", "UNKNOWN VENDOR"))
            items = []
            for event in events:
                if "Item" not in event and "Quantity" not in event:
                    continue
                item_code = _ensure_item(event.get("Item", "UNKNOWN ITEM"))
                items.append(
                    {
                        "item_code": item_code,
                        "qty": _number(event.get("Quantity"), 1.0),
                        "rate": _number(event.get("Net Price"), 0.0),
                        "uom": "Nos",
                        "schedule_date": day,
                    }
                )
            frappe.db.commit()
        except Exception as exc:
            frappe.db.rollback()
            findings["master_data_errors"].append({"po": po_id, "error": _error(exc)})
            continue

        if not items:
            findings["purchase_order_errors"].append(
                {"po": po_id, "error": "no item events in trace"}
            )
            continue
        try:
            doc = frappe.get_doc(
                {
                    "doctype": "Purchase Order",
                    "company": COMPANY,
                    "supplier": supplier,
                    "transaction_date": day,
                    "schedule_date": day,
                    "currency": CURRENCY,
                    "items": items,
                }
            )
            doc.insert(ignore_permissions=True)
            doc.submit()
            frappe.db.commit()
            findings["created"].append(doc.name)
        except Exception as exc:
            frappe.db.rollback()
            findings["purchase_order_errors"].append({"po": po_id, "error": _error(exc)})

    with open(out, "w", encoding="utf-8") as fh:
        json.dump(findings, fh, indent=2, default=str)
    return findings
