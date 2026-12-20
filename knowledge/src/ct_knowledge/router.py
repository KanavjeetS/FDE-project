"""Rule-based router (PHASE_8_PLAN D8, task 8.5). Pure: no database, no model, no LLM.

Routes: sql (a named metric from metrics.yaml with bound parameters), graph (documents linked to an
entity), lookup (documents or objects named by an id), composite (two structured halves joined by
"and", each routed on its own) and hybrid (passage search). The router never writes SQL. It names a
metric and binds an entity code; metrics.build turns that into the fixed catalog SELECT.

Order of the rules: composite, then a metric match (aggregate questions on an id still go to SQL),
then graph relation words, then lookup on any id, else hybrid. This follows D8 except that the
metric check comes before the id rule, so "total invoices on hold for sup.x" is SQL, not lookup.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final, Literal

Kind = Literal["lookup", "sql", "graph", "hybrid", "composite"]

AGGREGATE_WORDS: Final = (
    "total",
    "sum",
    "how many",
    "count",
    "number of",
    "average",
    "value",
    "worth",
)
RELATION_WORDS: Final = (
    "linked to",
    "related",
    "mention",
    "path from",
    "connected to",
    "references",
)
STRUCTURED_KINDS: Final = frozenset({"sql", "graph", "lookup"})

SUPPLIER_ID: Final = re.compile(r"\bsup\.[a-z0-9]+\.[A-Za-z0-9._@-]+", re.IGNORECASE)
PO_ID: Final = re.compile(r"\bpo\.[a-z0-9]+\.[A-Za-z0-9._@-]+", re.IGNORECASE)
INVOICE_ID: Final = re.compile(r"\binv\.[a-z0-9]+\.[A-Za-z0-9._@-]+", re.IGNORECASE)
VENDOR_CODE: Final = re.compile(r"\bvendorid_\d+\b", re.IGNORECASE)
PO_NUMBER: Final = re.compile(
    r"\b(?:purchase order|po)\s*(?:no\.?\s*|#\s*)?(\d{10})\b", re.IGNORECASE
)
DOCUMENT_ID: Final = re.compile(r"\bdoc-\d{6}\b", re.IGNORECASE)
SPLIT_AND: Final = re.compile(r"\s+and\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Route:
    """Where a question goes: params hold the metric or the entities, parts the sub-routes."""

    kind: Kind
    params: dict[str, Any] = field(default_factory=dict)
    parts: list[Route] = field(default_factory=list)


def _add(bucket: list[str], value: str) -> None:
    if value not in bucket:
        bucket.append(value)


def _blank(match: re.Match[str]) -> str:
    return " " * len(match.group(0))


def _id(raw: str) -> str:
    """An ontology id with its type and source segments in lower case; the key keeps its case."""
    head, middle, rest = [*raw.rstrip(".").split(".", 2), "", ""][:3]
    return ".".join([head.lower(), middle.lower(), rest])


def entities(text: str) -> dict[str, list[str]]:
    """Ontology ids, vendor codes, PO numbers and document ids, in order of appearance."""
    found: dict[str, list[str]] = {
        "supplier": [],
        "purchase_order": [],
        "invoice": [],
        "document": [],
    }
    for match in SUPPLIER_ID.finditer(text):
        _add(found["supplier"], _id(match.group(0)))
    masked = SUPPLIER_ID.sub(_blank, text)
    for match in VENDOR_CODE.finditer(masked):
        _add(found["supplier"], "vendorID_" + match.group(0).split("_", 1)[1])
    for match in PO_ID.finditer(text):
        _add(found["purchase_order"], _id(match.group(0)))
    masked = PO_ID.sub(_blank, masked)
    for match in PO_NUMBER.finditer(masked):
        _add(found["purchase_order"], match.group(1))
    for match in INVOICE_ID.finditer(text):
        _add(found["invoice"], _id(match.group(0)))
    for match in DOCUMENT_ID.finditer(text):
        _add(found["document"], match.group(0).upper())
    return found


def _metric(lowered: str, supplier: str | None) -> tuple[str, dict[str, Any]] | None:
    aggregate = any(word in lowered for word in AGGREGATE_WORDS)
    params: dict[str, Any] = {"supplier_code": supplier} if supplier else {}
    if "invoice" in lowered and re.search(r"\bon hold\b|\bhold\b", lowered):
        return "invoices_on_hold", params
    if re.search(r"\bopen\b", lowered) and "invoice" in lowered and aggregate:
        return "open_invoice_value", params
    if (
        re.search(r"\bopen\b", lowered)
        and re.search(r"\bpo\b|purchase orders?", lowered)
        and aggregate
    ):
        return "open_po_value", params
    if "invoice" in lowered and "status" in lowered:
        return "invoices_by_status", {}
    if "document" in lowered and "source" in lowered:
        return "documents_by_source", {}
    return None


def _single(text: str) -> Route:
    lowered = text.lower()
    found = entities(text)
    supplier = found["supplier"][0] if found["supplier"] else None
    metric = _metric(lowered, supplier)
    if metric is not None:
        name, params = metric
        return Route(kind="sql", params={"metric": name, "params": params})
    if any(word in lowered for word in RELATION_WORDS):
        return Route(kind="graph", params={"entities": found})
    if any(found.values()):
        return Route(kind="lookup", params={"entities": found})
    return Route(kind="hybrid")


def route(question: str) -> Route:
    """Route one question. Raises ValueError for an empty question."""
    text = " ".join(question.split())
    if not text:
        raise ValueError("empty question")
    pieces = SPLIT_AND.split(text)
    if len(pieces) == 2 and all(pieces):
        singles = [_single(piece) for piece in pieces]
        if all(single.kind in STRUCTURED_KINDS for single in singles):
            return Route(kind="composite", parts=singles)
    return _single(text)
