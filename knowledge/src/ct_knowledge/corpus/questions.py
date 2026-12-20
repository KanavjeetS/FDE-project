"""The 55 corpus questions with expected answers (PHASE_8_PLAN D1, task 8.2).

Categories and sizes: unstructured 20 (text facts), lookup 10 (ontology ids in documents),
structured 15 (SQL totals, expected value from the snapshot: 5 open value, 5 open PO value and 5
on-hold value for the seeded suppliers), graph 5 (documents linked to a supplier), permission 5
(legal contracts: only ct-analyst may see the answer).

Each row: {id, question, kind, expected_doc_ids, expected_value, expected_fact, users}. The first
five keys are the JSONL schema of PHASE_8_PLAN section 5. expected_fact is the text answer for the
unstructured, lookup and permission kinds, and the count for structured ones. users is
{allowed, denied}: the users whose principals match the document's ACL union (all copies), or the
ontology role set for structured and graph questions (ONTOLOGY_ROLES, D5).
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from ct_knowledge.auth import ONTOLOGY_ROLES, UserAccess
from ct_knowledge.corpus.generate import CorpusError

if TYPE_CHECKING:
    from ct_knowledge.corpus.generate import Doc, InvoiceRow, Snapshot

TEXT_SOURCES: Final = frozenset({"sharepoint", "s3", "files_txt", "files_eml", "db"})
CLOSED_STATUSES: Final = frozenset({"CLOSED", "CANCELLED"})
UNSTRUCTURED_PLAN: Final = (
    ("meeting_note", 6),
    ("it_ticket", 4),
    ("audit_finding", 4),
    ("policy", 3),
    ("po_email", 3),
)
LOOKUP_COUNT: Final = 10
STRUCTURED_OPEN_COUNT: Final = 5
STRUCTURED_PO_COUNT: Final = 5
# The on-hold questions name the five suppliers whose invoices scripts/seed_on_hold.py holds on
# learner1 (data/work/seed_on_hold.json). Each answer is the invoices_on_hold metric total.
SEEDED_HOLD_VENDORS: Final = (
    "vendorID_0103",
    "vendorID_0104",
    "vendorID_0105",
    "vendorID_0106",
    "vendorID_0107",
)
GRAPH_COUNT: Final = 5
PERMISSION_COUNT: Final = 5
GRAPH_MIN_DOCS: Final = 3


def _split(
    users: Mapping[str, UserAccess], allowed: Callable[[UserAccess], bool]
) -> dict[str, list[str]]:
    granted = sorted(name for name, access in users.items() if allowed(access))
    refused = sorted(name for name in users if name not in granted)
    return {"allowed": granted, "denied": refused}


def _is_open(invoice: InvoiceRow) -> bool:
    """Open for the metric and the questions alike: outstanding above zero and not cancelled."""
    return invoice.outstanding > 0 and invoice.status != "CANCELLED"


def _take(
    pool: Sequence[Doc],
    used: set[str],
    predicate: Callable[[Doc], bool],
    count: int,
    rng: random.Random,
) -> list[Doc]:
    candidates = sorted(
        (d for d in pool if d.doc_id not in used and predicate(d)), key=lambda d: d.doc_id
    )
    if len(candidates) < count:
        raise CorpusError(f"need {count} documents for a question, found {len(candidates)}")
    chosen = rng.sample(candidates, count)
    used.update(doc.doc_id for doc in chosen)
    return chosen


def _unstructured(doc: Doc) -> tuple[str, str]:
    facts = doc.facts
    if doc.kind == "meeting_note":
        return f"What decision was recorded at the meeting titled '{doc.title}'?", facts["decision"]
    if doc.kind == "it_ticket":
        return f"Which ticket covers the request titled '{doc.title}'?", facts["ticket"]
    if doc.kind == "audit_finding":
        return f"What exposure does the audit finding titled '{doc.title}' state?", facts[
            "exposure"
        ]
    if doc.kind == "policy":
        return f"What approval threshold does the policy note titled '{doc.title}' set?", facts[
            "threshold"
        ]
    return (
        f"What total does the email titled '{doc.title}' give for purchase order {facts['po_no']}?",
        facts["total"],
    )


def build_questions(
    docs: Sequence[Doc],
    snapshot: Snapshot,
    doc_acl: Mapping[str, frozenset[str]],
    users: Mapping[str, UserAccess],
    rng: random.Random,
    hold_vendors: Sequence[str] = SEEDED_HOLD_VENDORS,
) -> list[dict[str, Any]]:
    """The questions, numbered Q01 to Q55 in category order. Deterministic for a given rng.

    `hold_vendors` names the suppliers of the on-hold questions: the seeded five by default. The
    corpus tests pass five suppliers that hold invoices in their synthetic snapshot.
    """
    text_docs = [doc for doc in docs if doc.source in TEXT_SOURCES]
    used: set[str] = set()
    questions: list[dict[str, Any]] = []
    vendor = {supplier.id: supplier.vendor_code for supplier in snapshot.suppliers}

    def ask(
        kind: str,
        text: str,
        doc_ids: Sequence[str],
        value: str | None,
        fact: str | None,
        access: dict[str, list[str]],
    ) -> None:
        questions.append(
            {
                "id": f"Q{len(questions) + 1:02d}",
                "question": text,
                "kind": kind,
                "expected_doc_ids": sorted(doc_ids),
                "expected_value": value,
                "expected_fact": fact,
                "users": access,
            }
        )

    def doc_access(doc_ids: Sequence[str]) -> dict[str, list[str]]:
        acl: set[str] = set()
        for doc_id in doc_ids:
            acl |= doc_acl.get(doc_id, frozenset())
        return _split(users, lambda a: bool((a.groups | {f"role:{r}" for r in a.roles}) & acl))

    def ontology_access() -> dict[str, list[str]]:
        return _split(users, lambda a: bool(a.roles & ONTOLOGY_ROLES))

    for kind, count in UNSTRUCTURED_PLAN:

        def _of_kind(doc: Doc, kind: str = kind) -> bool:
            return doc.kind == kind

        for doc in _take(text_docs, used, _of_kind, count, rng):
            text, fact = _unstructured(doc)
            ask("unstructured", text, [doc.doc_id], None, fact, doc_access([doc.doc_id]))

    by_po: dict[str, list[str]] = {}
    for doc in text_docs:
        for key in doc.keys:
            if key.startswith("po."):
                by_po.setdefault(key, []).append(doc.doc_id)
    for po_id in rng.sample(sorted(by_po), LOOKUP_COUNT):
        ids = by_po[po_id]
        ask(
            "lookup",
            f"Which documents reference purchase order {po_id}?",
            ids,
            None,
            po_id,
            doc_access(ids),
        )

    # The dev ontology holds no invoices on hold, so the on-hold questions would all be zero. These
    # ask for the open invoice value per supplier instead (outstanding above zero, not cancelled),
    # which the open_invoice_value metric computes over kl.v_invoice.
    open_holders = sorted(
        {i.supplier_id for i in snapshot.invoices if i.supplier_id in vendor and _is_open(i)}
    )
    if len(open_holders) < STRUCTURED_OPEN_COUNT:
        raise CorpusError("fewer suppliers with open invoices than the structured questions need")
    for supplier_id in rng.sample(open_holders, STRUCTURED_OPEN_COUNT):
        open_invoices = [
            i for i in snapshot.invoices if i.supplier_id == supplier_id and _is_open(i)
        ]
        total = sum((i.outstanding for i in open_invoices), Decimal("0"))
        ask(
            "structured",
            f"What is the total open invoice value in EUR for {vendor[supplier_id]}?",
            [],
            f"{total:.2f}",
            f"open_invoices={len(open_invoices)}",
            ontology_access(),
        )
    po_suppliers = sorted(
        {p.supplier_id for p in snapshot.purchase_orders if p.supplier_id in vendor}
    )
    if len(po_suppliers) < STRUCTURED_PO_COUNT:
        raise CorpusError("fewer suppliers with purchase orders than the structured questions need")
    for supplier_id in rng.sample(po_suppliers, STRUCTURED_PO_COUNT):
        open_pos = [
            p
            for p in snapshot.purchase_orders
            if p.supplier_id == supplier_id and p.status not in CLOSED_STATUSES
        ]
        total = sum((p.total for p in open_pos), Decimal("0"))
        ask(
            "structured",
            f"What is the total open purchase order value in EUR for {vendor[supplier_id]}?",
            [],
            f"{total:.2f}",
            f"open_pos={len(open_pos)}",
            ontology_access(),
        )

    # Answered by the invoices_on_hold metric (router.py: "invoice" with "on hold"), which sums
    # amount_eur of the held invoices of one supplier over kl.v_invoice (migration 0016).
    for vendor_code in hold_vendors:
        supplier_ids = sorted(s.id for s in snapshot.suppliers if s.vendor_code == vendor_code)
        if len(supplier_ids) != 1:
            raise CorpusError(f"{vendor_code} must name exactly one supplier in the snapshot")
        held = [i for i in snapshot.invoices if i.supplier_id == supplier_ids[0] and i.on_hold]
        if not held:
            raise CorpusError(f"{vendor_code} has no invoice on hold in the snapshot")
        total = sum((i.amount for i in held), Decimal("0"))
        ask(
            "structured",
            f"What is the total value in EUR of invoices on hold for {vendor_code}?",
            [],
            f"{total:.2f}",
            f"on_hold_invoices={len(held)}",
            ontology_access(),
        )

    by_supplier: dict[str, list[str]] = {}
    for doc in text_docs:
        if doc.supplier is not None:
            by_supplier.setdefault(doc.supplier.id, []).append(doc.doc_id)
    eligible = sorted(s for s, ids in by_supplier.items() if len(ids) >= GRAPH_MIN_DOCS)
    for supplier_id in rng.sample(eligible, GRAPH_COUNT):
        ids = by_supplier[supplier_id]
        ask(
            "graph",
            f"Which documents are linked to supplier {vendor[supplier_id]}?",
            ids,
            None,
            None,
            ontology_access(),
        )

    for doc in _take(text_docs, used, lambda d: d.kind == "contract", PERMISSION_COUNT, rng):
        ask(
            "permission",
            f"What termination notice period does contract {doc.facts['ref']} set?",
            [doc.doc_id],
            None,
            f"{doc.facts['notice_days']} days",
            doc_access([doc.doc_id]),
        )

    planned = (
        sum(count for _, count in UNSTRUCTURED_PLAN)
        + LOOKUP_COUNT
        + STRUCTURED_OPEN_COUNT
        + STRUCTURED_PO_COUNT
        + len(hold_vendors)
        + GRAPH_COUNT
        + PERMISSION_COUNT
    )
    if len(questions) != planned:
        raise CorpusError("the question plan did not produce the expected number of questions")
    return questions
