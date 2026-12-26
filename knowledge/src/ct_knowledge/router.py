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

Kind = Literal["lookup", "sql", "graph", "hybrid", "composite", "clarify"]
Measure = Literal["count", "sum", "average", "status_counts", "status_amounts"]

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
# A caller may label a replay without inserting unparsed prose into the
# financial predicate. The full question still keys the cache; only a strict
# opaque 32-hex identifier in this final position is non-semantic.
REQUEST_TAG: Final = re.compile(r" \[request-id:[0-9a-fA-F]{32}\]$")
SPLIT_AND: Final = re.compile(r"\s+and\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Route:
    """Where a question goes: params hold the metric or the entities, parts the sub-routes."""

    kind: Kind
    params: dict[str, Any] = field(default_factory=dict)
    parts: list[Route] = field(default_factory=list)
    measure: Measure | None = None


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


# A bounded grammar, not a keyword fallback: after parsing the entity, aggregation,
# dimensional filters and harmless glue, every token must be accounted for. An
# unknown supplier, foreign currency or time interval must never widen a query.
_INVOICE = re.compile(r"\binvoices?\b")
_PO = re.compile(r"\b(?:purchase orders?|pos?)\b")
_COUNT = re.compile(r"\b(?:how many|(?:total )?(?:number of|count(?: of)?|quantity of))\b")
_AVERAGE = re.compile(r"\b(?:average|avg|mean)\b")
_SUM = re.compile(r"\b(?:sum|total|how much|combined)\b")
_MONEY = re.compile(r"\b(?:amounts?|values?|worth|balances?)\b")
_BREAKDOWN = re.compile(r"\b(?:by|per|grouped by|broken down by) status\b")
_NEGATED_HOLD = re.compile(r"\b(?:not (?:on hold|held)|off hold|without (?:a )?hold)\b")
_HOLD = re.compile(r"\b(?:on hold|held)\b")
_STATUS = re.compile(r"\b(?:open|draft|submitted|paid|cancelled|canceled)\b")
_GLUE = re.compile(
    r"\b(?:what|is|are|the|of|all|for|from|those|there|in|currently|please|"
    r"calculate|compute|show|me|give|us|their|our|to|that|which|"
    r"with|a|an|does|do|we)\b"
)
# Singular named supplier requires a real bound code; don't discard an unknown
# label and return every supplier. Only these literal spellings are neutral.
_SUPPLIER = re.compile(r"\b(?:supplier|vendor) (?=supplierkey\b)")
# Subject inversion is a separate, fully anchored grammar: possession is not
# an ignorable word in arbitrary financial clauses (e.g. "have been held").
_COUNT_OBJECT = (
    r"(?:(?:open|draft|submitted|paid|cancelled|canceled|held|not held) )?"
    r"(?:invoices?|purchase orders?|pos?)(?: (?:not on hold|on hold|off hold))?"
)
_COUNT_SUBJECT = r"(?:the )?(?:(?:supplier|vendor) )?supplierkey"
_POSSESSIVE_COUNT = re.compile(
    rf"how many (?P<object>{_COUNT_OBJECT}) does {_COUNT_SUBJECT}"
    r" (?:currently )?have(?P<hold> not on hold| on hold| off hold)?"
)
_INVERTED_HAS_COUNT = re.compile(rf"how many (?P<object>{_COUNT_OBJECT}) has {_COUNT_SUBJECT}")
_CLARIFY = Route(kind="clarify")


def _financial(text: str, found: dict[str, list[str]]) -> Route | None:
    lowered = text.lower().strip(" ?!.")
    invoice, po = bool(_INVOICE.search(lowered)), bool(_PO.search(lowered))
    if not invoice and not po:
        return None
    # Document/graph requests containing the word invoice aren't financial metrics.
    if not any(
        p.search(lowered) for p in (_COUNT, _AVERAGE, _SUM, _MONEY, _HOLD, _BREAKDOWN, _STATUS)
    ) and not re.search(r"\b(?:hold|status|median|minimum|maximum)\b", lowered):
        return None
    # An explicit invoice object can be read as one object; never compute a
    # portfolio-wide aggregate for an identifier intended to narrow the scope.
    if (
        len(found["invoice"]) == 1
        and not any(p.search(lowered) for p in (_COUNT, _AVERAGE, _SUM, _MONEY))
        and not (found["supplier"] or found["purchase_order"])
        and (
            re.fullmatch(
                r"(?:what is the (?:hold )?status of (?:invoice )?|"
                r"is (?:invoice )?)" + re.escape(found["invoice"][0].lower()) + r"(?: on hold)?",
                lowered,
            )
        )
    ):
        return Route(kind="lookup", params={"entities": found})
    if (
        invoice == po
        or len(found["supplier"]) > 1
        or any(found[key] for key in ("purchase_order", "invoice", "document"))
    ):
        return _CLARIFY

    # Replace recognised IDs before token processing; their data is always a
    # bound parameter. Scope/principals are supplied by the caller, never here.
    if re.search(r"\b(for|from|in|excluding|except)$", lowered):
        return _CLARIFY
    lower = SUPPLIER_ID.sub("supplierkey", lowered)
    lower = VENDOR_CODE.sub("supplierkey", lower)
    if found["supplier"]:
        possession = _POSSESSIVE_COUNT.fullmatch(lower)
        inverted = _INVERTED_HAS_COUNT.fullmatch(lower)
        if possession is not None:
            lower = f"how many {possession['object']}{possession['hold'] or ''} supplierkey"
        elif inverted is not None:
            lower = f"how many {inverted['object']} supplierkey"
        lower = _SUPPLIER.sub("", lower).replace("supplierkey", "", 1)
    lower = (_INVOICE if invoice else _PO).sub(" ", lower)
    lower, breakdown = _BREAKDOWN.subn(" ", lower)
    lower, negative = _NEGATED_HOLD.subn(" ", lower)
    lower, held = _HOLD.subn(" ", lower)
    states = _STATUS.findall(lower)
    lower = _STATUS.sub(" ", lower)
    lower, counts = _COUNT.subn(" ", lower)
    lower, averages = _AVERAGE.subn(" ", lower)
    lower, totals = _SUM.subn(" ", lower)
    lower, amounts = _MONEY.subn(" ", lower)
    lower, euros = re.subn(r"\b(?:eur|euros?)\b|€", " ", lower)
    lower, outstanding = re.subn(r"\boutstanding\b", " ", lower)
    remaining = " ".join(_GLUE.sub(" ", lower).split())
    if remaining or sum((bool(counts), bool(averages), bool(totals))) > 1:
        return _CLARIFY
    if (counts and (amounts or euros)) or len(states) + negative + held > 1:
        return _CLARIFY
    if outstanding and ("open" not in states or po):
        return _CLARIFY
    supplier = found["supplier"][0] if found["supplier"] else None
    params: dict[str, Any] = {"supplier_code": supplier} if supplier else {}
    if breakdown:
        if not invoice or supplier or states or negative or held or averages or outstanding:
            return _CLARIFY
        return Route(
            "sql",
            {"metric": "invoices_by_status", "params": {}},
            measure="status_amounts" if totals or amounts else "status_counts",
        )
    scope = (
        "unheld"
        if negative
        else "held"
        if held
        else states[0].replace("canceled", "cancelled")
        if states
        else "all"
    )
    if po and scope != "open":
        return _CLARIFY
    if not (counts or averages or totals or amounts):
        return _CLARIFY
    if (totals or averages) and not (amounts or euros or outstanding or "how much" in lowered):
        return _CLARIFY
    measure: Measure = "count" if counts else "average" if averages else "sum"
    if measure == "sum" and scope in {"held", "open"}:
        name = (
            "invoices_on_hold"
            if scope == "held"
            else ("open_po_value" if po else "open_invoice_value")
        )
        return Route("sql", {"metric": name, "params": params}, measure=measure)
    if invoice:
        params["population"] = scope
    return Route(
        "sql",
        {"metric": "invoice_summary" if invoice else "open_po_summary", "params": params},
        measure=measure,
    )


def _single(text: str) -> Route:
    lowered = text.lower()
    found = entities(text)
    financial = _financial(text, found)
    if financial is not None:
        return financial
    if "document" in lowered and "source" in lowered:
        return Route("sql", {"metric": "documents_by_source", "params": {}})
    if any(word in lowered for word in RELATION_WORDS):
        return Route(kind="graph", params={"entities": found})
    if any(found.values()):
        return Route(kind="lookup", params={"entities": found})
    return Route(kind="hybrid")


def route(question: str) -> Route:
    """Route one question. Raises ValueError for an empty question."""
    text = REQUEST_TAG.sub("", " ".join(question.split()))
    if not text:
        raise ValueError("empty question")
    pieces = SPLIT_AND.split(text)
    if len(pieces) == 2 and all(pieces):
        singles = [_single(piece) for piece in pieces]
        if any(single.kind == "clarify" for single in singles):
            return _CLARIFY
        if any(single.kind == "sql" for single in singles):
            if any(single.kind != "sql" for single in singles):
                return _CLARIFY
            bindings = [single.params.get("params", {}).get("supplier_code") for single in singles]
            if bool(bindings[0]) != bool(bindings[1]):
                return _CLARIFY
        if all(single.kind in STRUCTURED_KINDS for single in singles):
            return Route(kind="composite", parts=singles)
    return _single(text)
