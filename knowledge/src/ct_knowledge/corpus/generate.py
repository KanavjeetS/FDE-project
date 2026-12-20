"""Seeded synthetic enterprise corpus for Phase 8 (PHASE_8_PLAN D1, task 8.2).

`python -m ct_knowledge.corpus` reads the ontology (ont.supplier, ont.purchase_order, ont.invoice)
read-only, samples suppliers with a seeded RNG, and writes data/raw/enterprise/:

  sharepoint/tree/<dept>/<loc>.md     content; mock delta pages in sharepoint/delta/page-NNNN.json
                                      (item id = <loc>, permissions = the ACL)
  s3/<dept>/<loc>.md                  uploaded by task 8.6 to bucket ct-raw; key enterprise/s3/...
  files/txt/<loc>.txt, files/eml/<loc>.eml
  docs/<loc>.pdf, docs/<loc>.png      scans for Docling (kept small)
  tables/supplier_scorecard.csv, tables/invoice_holds.csv, tables/po_summary.xlsx
  db/changes.jsonl                    postgres_cdc events for table supplier_note (row id = <loc>)
  acl.jsonl                           one row per location: source_system, source_uri, principals
  questions.jsonl                     55 questions (see corpus/questions.py)

source_uri is what the Phase 1 connector reports: sharepoint/<item id>, paths relative to
data/raw/enterprise for local files and tables, the S3 object key, and supplier_note/<row id>.

Text documents start with a header (Title, Doc, Kind, Status, Date, Keys, then Body:). Keys are
ontology ids (sup.*, po.*, inv.*). Doc ids are DOC-NNNNNN; exact copies keep the id, near copies
add -N<k>, and hard negatives get their own DOC-HN-NNNNNN id with one body number changed.

Determinism: all content comes from random.Random(seed). The only bytes that vary between
builds are the zip entry times inside the xlsx file, which openpyxl writes at save time.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import shutil
import sys
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Final

from ct_knowledge.auth import CONFIG_DIR, UserAccess, load_users

SEED: Final = 7
DEFAULT_DOCS: Final = 4000
SNAPSHOT_SUPPLIERS: Final = 200
REPO_ROOT: Final = Path(__file__).resolve().parents[4]
ENTERPRISE_DIR: Final = REPO_ROOT / "data/raw/enterprise"
EXACT_COPY_SHARE: Final = 0.30
NEAR_COPY_SHARE: Final = 0.15
HARD_NEGATIVES_AT_DEFAULT: Final = 200
SHAREPOINT_PAGE_SIZE: Final = 500
GRAPH_BASE: Final = "https://graph.microsoft.com/v1.0/drives/ct-mock/root/delta"

# Quota per source at DEFAULT_DOCS (4,000 base documents). Scaled for other sizes.
PAPER_QUOTAS: Final[dict[str, int]] = {
    "sharepoint": 1320,
    "s3": 1000,
    "files_eml": 700,
    "files_txt": 600,
    "db": 300,
    "pdf": 60,
    "png": 20,
}
QUOTA_ORDER: Final = tuple(PAPER_QUOTAS)
TEXT_SOURCES: Final = ("sharepoint", "s3", "files_txt")
SYSTEM_OF: Final[dict[str, str]] = {
    "sharepoint": "sharepoint",
    "s3": "s3",
    "files_txt": "local_files",
    "files_eml": "local_files",
    "db": "postgres_cdc",
    "pdf": "documents",
    "png": "documents",
}

KINDS: Final = (
    ("contract", 10),
    ("po_email", 16),
    ("invoice_note", 18),
    ("supplier_profile", 10),
    ("policy", 8),
    ("meeting_note", 10),
    ("it_ticket", 10),
    ("audit_finding", 8),
)
DEPT_OF: Final[dict[str, str]] = {
    "contract": "legal",
    "po_email": "procurement",
    "invoice_note": "finance",
    "supplier_profile": "procurement",
    "policy": "exec",
    "meeting_note": "exec",
    "it_ticket": "it",
    "audit_finding": "finance",
}
EXTRA_ACL: Final[dict[str, tuple[str, ...]]] = {
    "invoice_note": ("role:ap_clerk", "role:ap_manager", "role:approver"),
    "audit_finding": ("role:ap_manager",),
}
POLICY_ACL: Final = (
    "group:exec",
    "group:finance",
    "group:it",
    "group:legal",
    "group:procurement",
)
STATUS_WEIGHTS: Final = (("draft", 20), ("review", 20), ("signed", 35), ("approved", 25))
REASONS: Final = (
    "unit price differs from the purchase order",
    "goods receipt is missing",
    "tax amount does not match the supplier record",
    "duplicate invoice number suspected",
    "service confirmation not yet received",
)
DECISIONS: Final = (
    "renew for twelve months with the same terms",
    "move to quarterly price review",
    "issue a corrective action plan",
    "add a second source for the category",
    "hold new orders until the audit closes",
)
FILLER: Final = (
    "The parties confirmed the scope of supply during the last quarterly review.",
    "Delivery performance was tracked against the agreed service levels for the period.",
    "Any change to pricing must be approved in writing before it takes effect.",
    "Supporting documents are retained in the document management system for seven years.",
    "The supplier must provide certificates of conformity with each delivery batch.",
    "Disputes are escalated to the category manager within five working days.",
    "Quality incidents are logged in the supplier scorecard and reviewed monthly.",
    "Invoices must quote the purchase order number to be matched automatically.",
    "Price adjustments follow the indexation clause agreed in the framework agreement.",
    "Sustainability reporting is requested annually and reviewed by the sourcing board.",
    "Access to the supplier portal is granted only to named contacts on the approved list.",
    "The contract owner reviews insurance certificates before each renewal date.",
    "Payment runs are scheduled weekly and exceptions are reported to the controller.",
    "Lead times are measured from order approval to goods receipt in the warehouse.",
    "Audit rights extend to sub-contractors used for the supply of regulated goods.",
    "Confidential information must be handled under the non-disclosure terms of the agreement.",
    "The category team maintains the list of approved alternative suppliers.",
    "Service credits apply when availability falls below the target in any month.",
    "Onboarding checks include sanctions screening and bank account verification.",
    "Exceptions to these terms require sign-off from the finance business partner.",
    "Forecasts are shared with the supplier every month to protect capacity.",
    "Packaging requirements are listed in the annex and checked at goods receipt.",
    "Renewal discussions start six months before the current term expires.",
    "The steering group meets quarterly to review spend and supplier risk.",
    "Records of approval are kept with the purchase order in the ERP system.",
    "Training on the procurement policy is mandatory for all new budget holders.",
    "Warranty claims must be notified within thirty days of discovering the defect.",
    "Electronic invoices are preferred and processed through the standard intake channel.",
    "Continuity plans must be tested at least once per contract year.",
    "The supplier acknowledges the code of conduct and the anti-bribery policy.",
)
NEAR_SYNONYMS: Final = (
    (" must ", " shall "),
    ("reviewed", "assessed"),
    ("approved", "signed off"),
    ("supplier", "vendor"),
    ("monthly", "every month"),
    ("annually", "once a year"),
    ("Access", "Entry"),
)
_STANDALONE_NUMBER = re.compile(r"(?<![\w.])\d+(?![\w.])")


class CorpusError(ValueError):
    """The corpus cannot be built from the snapshot it was given."""


@dataclass(frozen=True)
class SupplierRow:
    id: str
    vendor_code: str
    name: str
    blocked: bool
    rating: str | None


@dataclass(frozen=True)
class PurchaseOrderRow:
    id: str
    document_no: str
    status: str
    total: Decimal
    supplier_id: str


@dataclass(frozen=True)
class InvoiceRow:
    id: str
    supplier_invoice_no: str | None
    amount: Decimal
    status: str
    on_hold: bool
    hold_comment: str | None
    supplier_id: str
    outstanding: Decimal = Decimal("0")


@dataclass
class Snapshot:
    """Ontology rows the corpus cites. Read-only: see read_snapshot."""

    suppliers: tuple[SupplierRow, ...]
    purchase_orders: tuple[PurchaseOrderRow, ...]
    invoices: tuple[InvoiceRow, ...]


@dataclass(frozen=True)
class Doc:
    """One base document: its facts, its ontology links and the text every copy is built from."""

    number: int
    doc_id: str
    kind: str
    dept: str
    title: str
    status: str
    day: date
    supplier: SupplierRow | None
    po: PurchaseOrderRow | None
    invoice: InvoiceRow | None
    keys: tuple[str, ...]
    body: str
    facts: Mapping[str, str] = field(default_factory=dict)
    source: str = ""


@dataclass(frozen=True)
class Location:
    """One place a content object sits, with its ACL and the bytes or event stored there."""

    loc_id: str
    doc_id: str
    role: str
    source: str
    system: str
    source_uri: str
    rel_path: str | None
    principals: tuple[str, ...]
    data: bytes | None = None
    event: Mapping[str, Any] | None = None
    modified: str = ""


def plan_quotas(n_docs: int) -> dict[str, int]:
    """Documents per source. The paper quotas at 4,000; other sizes are scaled and balanced."""
    if n_docs < len(QUOTA_ORDER):
        raise ValueError(f"need at least {len(QUOTA_ORDER)} documents, got {n_docs}")
    if n_docs == DEFAULT_DOCS:
        return dict(PAPER_QUOTAS)
    quotas = {
        name: max(1, round(count * n_docs / DEFAULT_DOCS)) for name, count in PAPER_QUOTAS.items()
    }
    quotas["db"] += n_docs - sum(quotas.values())
    if quotas["db"] < 1:
        raise ValueError(f"cannot scale the quotas to {n_docs} documents")
    return quotas


def read_snapshot(
    conn: Any, *, supplier_count: int = SNAPSHOT_SUPPLIERS, seed: int = SEED
) -> Snapshot:
    """Suppliers with on-hold invoices first, then a seeded sample; their POs and invoices.

    Only SELECT statements run. The caller opens the connection read-only.
    """
    rng = random.Random(seed)  # noqa: S311 (seeded sample, not security)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, vendor_code, name, blocked_for_invoices, rating "
            "FROM ont.supplier ORDER BY id"
        )
        all_rows = list(cur.fetchall())
        cur.execute(
            "SELECT DISTINCT supplier_id FROM ont.invoice WHERE on_hold ORDER BY supplier_id"
        )
        held = {row[0] for row in cur.fetchall()}
    with_holds = [row for row in all_rows if row[0] in held][:supplier_count]
    rest = [row for row in all_rows if row[0] not in held]
    extra = max(0, supplier_count - len(with_holds))
    chosen = sorted(with_holds + rng.sample(rest, min(extra, len(rest))), key=lambda row: row[0])
    suppliers = tuple(
        SupplierRow(
            id=row[0],
            vendor_code=row[1],
            name=row[2],
            blocked=bool(row[3]),
            rating=row[4],
        )
        for row in chosen
    )
    ids = [supplier.id for supplier in suppliers]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, document_no, status, grand_total_eur, supplier_id "
            "FROM ont.purchase_order WHERE supplier_id = ANY(%s) ORDER BY id",
            (ids,),
        )
        pos = tuple(
            PurchaseOrderRow(
                id=r[0], document_no=r[1], status=r[2], total=Decimal(r[3]), supplier_id=r[4]
            )
            for r in cur.fetchall()
        )
        cur.execute(
            "SELECT id, supplier_invoice_no, amount_eur, status, on_hold, "
            "hold_comment, supplier_id, outstanding_eur "
            "FROM ont.invoice WHERE supplier_id = ANY(%s) ORDER BY id",
            (ids,),
        )
        invoices = tuple(
            InvoiceRow(
                id=r[0],
                supplier_invoice_no=r[1],
                amount=Decimal(r[2]),
                status=r[3],
                on_hold=bool(r[4]),
                hold_comment=r[5],
                supplier_id=r[6],
                outstanding=Decimal(r[7]) if r[7] is not None else Decimal("0"),
            )
            for r in cur.fetchall()
        )
    return Snapshot(suppliers=suppliers, purchase_orders=pos, invoices=invoices)


# Documents -----------------------------------------------------------------------------------


def _pick(rng: random.Random, items: Sequence[Any]) -> Any:
    return items[rng.randrange(len(items))]


def _compose(
    kind: str,
    rng: random.Random,
    number: int,
    supplier: SupplierRow | None,
    po: PurchaseOrderRow | None,
    invoice: InvoiceRow | None,
    day: date,
) -> tuple[str, str, dict[str, str]]:
    """Title, body and question facts for one document of the given kind (ASCII only)."""
    name = supplier.name if supplier else "all suppliers"
    vendor = supplier.vendor_code if supplier else "group-wide"
    facts: dict[str, str] = {}
    if kind == "contract":
        ref = f"CTR-{number:05d}"
        days = _pick(rng, (14, 30, 45, 60, 90))
        notice = _pick(rng, (30, 60, 90, 120))
        cap = rng.randint(50, 900) * 1000
        facts = {
            "ref": ref,
            "payment_days": str(days),
            "notice_days": str(notice),
            "cap": f"EUR {cap:,}",
        }
        title = f"Contract {ref} {name}"
        lead = [
            f"Contract {ref} with {name} ({vendor}) sets payment terms at net {days} days "
            f"from receipt of a valid invoice.",
            f"The aggregate liability cap is EUR {cap:,}.",
            f"Either party may terminate on {notice} days written notice.",
        ]
    elif kind == "po_email":
        po_no = po.document_no if po else str(2000000000 + number)
        total = po.total if po else Decimal(rng.randint(500, 9000)) + Decimal("0.50")
        delivery = (day + timedelta(days=rng.randint(7, 60))).isoformat()
        facts = {"po_no": po_no, "total": f"EUR {total:,.2f}", "delivery": delivery}
        title = f"PO {po_no} follow-up {name}"
        lead = [
            f"Purchase order number {po_no} for {name} totals EUR {total:,.2f}.",
            f"Goods are due by {delivery}.",
        ]
    elif kind == "invoice_note":
        inv_no = (
            invoice.supplier_invoice_no
            if invoice and invoice.supplier_invoice_no
            else f"INV-{number:06d}"
        )
        amount = invoice.amount if invoice else Decimal(rng.randint(200, 5000)) + Decimal("0.25")
        reason = _pick(rng, REASONS)
        facts = {"invoice_no": inv_no, "amount": f"EUR {amount:,.2f}", "reason": reason}
        title = f"Invoice hold note {inv_no} {name}"
        lead = [
            f"Supplier invoice reference {inv_no} for {name} "
            f"(EUR {amount:,.2f}) is on hold: {reason}."
        ]
    elif kind == "supplier_profile":
        rating = _pick(rng, ("A", "B", "C"))
        risk = rng.randint(10, 90)
        facts = {"rating": rating, "risk": str(risk)}
        title = f"Supplier profile {vendor}"
        lead = [f"Vendor code {vendor} carries rating {rating} and risk score {risk}."]
    elif kind == "policy":
        threshold = _pick(rng, (5000, 10000, 25000))
        facts = {"threshold": f"EUR {threshold:,}"}
        title = f"Policy note PN-{number:05d}"
        lead = [f"Approvals above EUR {threshold:,} need a second approver under this policy note."]
    elif kind == "meeting_note":
        decision = _pick(rng, DECISIONS)
        facts = {"decision": decision}
        title = f"Supplier review meeting {name} {day.isoformat()}"
        lead = [f"Decision for {name}: {decision}. The review owner is recorded in the minutes."]
    elif kind == "it_ticket":
        ticket = f"INC-{number:06d}"
        priority = f"P{rng.randint(1, 4)}"
        facts = {"ticket": ticket, "priority": priority}
        title = f"IT ticket {ticket} supplier portal access"
        lead = [f"Ticket {ticket} requests supplier portal access for {name}; priority {priority}."]
    else:
        count = rng.randint(2, 20)
        exposure = rng.randint(1000, 90000)
        ref = f"AF-{number:05d}"
        facts = {"ref": ref, "exposure": f"EUR {exposure:,}"}
        title = f"Audit finding {ref} {name}"
        lead = [
            f"Finding {ref}: {count} invoices above threshold lack a matching "
            f"purchase order for {name}; "
            f"exposure EUR {exposure:,}."
        ]
    fillers = rng.sample(FILLER, rng.randint(5, 8))
    return title, "\n".join(lead + fillers), facts


def _make_doc(number: int, rng: random.Random, snapshot: Snapshot, pools: _Pools) -> Doc:
    kind = rng.choices([k for k, _ in KINDS], weights=[w for _, w in KINDS])[0]
    supplier: SupplierRow | None
    invoice: InvoiceRow | None = None
    po: PurchaseOrderRow | None = None
    if kind == "invoice_note" and pools.invoice_suppliers:
        supplier = _pick(rng, pools.invoice_suppliers)
        invoice = _pick(rng, pools.invoices_by_supplier[supplier.id])
    elif kind == "policy" and rng.random() < 0.5:
        supplier = None
    else:
        supplier = _pick(rng, snapshot.suppliers)
    has_pos = supplier is not None and supplier.id in pools.pos_by_supplier
    if (
        has_pos
        and supplier is not None
        and (kind in {"po_email", "invoice_note"} or rng.random() < 0.5)
    ):
        po = _pick(rng, pools.pos_by_supplier[supplier.id])
    day = date(2024, 1, 1) + timedelta(days=rng.randint(0, 1000))
    status = rng.choices([s for s, _ in STATUS_WEIGHTS], weights=[w for _, w in STATUS_WEIGHTS])[0]
    title, body, facts = _compose(kind, rng, number, supplier, po, invoice, day)
    keys = [supplier.id] if supplier else []
    if po is not None and (
        kind in {"po_email", "invoice_note", "audit_finding"} or rng.random() < 0.3
    ):
        keys.append(po.id)
    if invoice is not None and (kind == "invoice_note" or rng.random() < 0.2):
        keys.append(invoice.id)
    dept = DEPT_OF[kind]
    return Doc(
        number=number,
        doc_id=f"DOC-{number:06d}",
        kind=kind,
        dept=dept,
        title=title,
        status=status,
        day=day,
        supplier=supplier,
        po=po,
        invoice=invoice,
        keys=tuple(keys),
        body=body,
        facts=facts,
    )


@dataclass(frozen=True)
class _Pools:
    pos_by_supplier: Mapping[str, list[PurchaseOrderRow]]
    invoices_by_supplier: Mapping[str, list[InvoiceRow]]
    invoice_suppliers: list[SupplierRow]


def _pools(snapshot: Snapshot) -> _Pools:
    pos: dict[str, list[PurchaseOrderRow]] = {}
    for po in snapshot.purchase_orders:
        pos.setdefault(po.supplier_id, []).append(po)
    invoices: dict[str, list[InvoiceRow]] = {}
    for invoice in snapshot.invoices:
        invoices.setdefault(invoice.supplier_id, []).append(invoice)
    with_invoices = [s for s in snapshot.suppliers if s.id in invoices]
    return _Pools(
        pos_by_supplier=pos, invoices_by_supplier=invoices, invoice_suppliers=with_invoices
    )


def _acl(doc: Doc) -> tuple[str, ...]:
    if doc.kind == "policy":
        return POLICY_ACL
    return tuple(sorted({f"group:{doc.dept}", *EXTRA_ACL.get(doc.kind, ())}))


# Renderers -----------------------------------------------------------------------------------


def render_text(
    title: str, doc_id: str, kind: str, status: str, day: date, keys: Sequence[str], body: str
) -> str:
    keys_line = " ".join(keys) if keys else "none"
    return (
        f"Title: {title}\nDoc: {doc_id}\nKind: {kind}\nStatus: {status}\nDate: {day.isoformat()}\n"
        f"Keys: {keys_line}\nBody:\n{body}\n"
    )


def _doc_text(doc: Doc, body: str | None = None, doc_id: str | None = None) -> str:
    return render_text(
        doc.title, doc_id or doc.doc_id, doc.kind, doc.status, doc.day, doc.keys, body or doc.body
    )


def near_body(body: str, rng: random.Random) -> str:
    """Two synonym swaps, no numbers touched: a near copy with the same facts."""
    applied = [pair for pair in NEAR_SYNONYMS if pair[0] in body]
    chosen = rng.sample(applied, min(2, len(applied))) if applied else []
    text = body
    for old, new in chosen:
        text = text.replace(old, new, 1)
    return text if text != body else "Restated for reference. " + body


def hard_body(body: str) -> str:
    """One standalone number moved by seven: a distinct fact, almost the same text."""
    match = _STANDALONE_NUMBER.search(body)
    if match is None:
        return body + " Reference 7."
    value = int(match.group(0)) + 7
    return body[: match.start()] + str(value) + body[match.end() :]


def render_eml(doc: Doc) -> bytes:
    message = EmailMessage()
    message["From"] = f"{doc.dept}-desk@ct-example.test"
    message["To"] = "ap-team@ct-example.test"
    message["Subject"] = doc.title
    message["Date"] = format_datetime(
        datetime(doc.day.year, doc.day.month, doc.day.day, 9, 0, tzinfo=UTC)
    )
    message["Message-ID"] = f"<{doc.doc_id.lower()}@ct-example.test>"
    message["X-CT-Doc"] = doc.doc_id
    message["X-CT-Kind"] = doc.kind
    message["X-CT-Status"] = doc.status
    message["X-CT-Date"] = doc.day.isoformat()
    message["X-CT-Keys"] = " ".join(doc.keys) if doc.keys else "none"
    message.set_content(doc.body + "\n")
    return message.as_bytes()


def _pdf_bytes(lines: Sequence[str]) -> bytes:
    """A one-page text PDF with Helvetica, written by hand (no PDF library needed)."""

    def escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream_lines = ["BT", "/F1 10 Tf", "12 TL", "50 760 Td"]
    stream_lines += [f"({escape(line)}) Tj T*" for line in lines[:60]]
    stream_lines.append("ET")
    stream = ("\n".join(stream_lines) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def _png_bytes(lines: Sequence[str]) -> bytes:
    """A grey page with the first lines of the text, as a scan for Docling to read."""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("L", (1240, 1754), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=22)
    y = 80
    for line in lines[:40]:
        draw.text((60, y), line[:110], fill=0, font=font)
        y += 36
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _wrapped(text: str, width: int) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        lines.extend(textwrap.wrap(raw, width) or [""])
    return lines


# Locations -----------------------------------------------------------------------------------


def _place(source: str, loc_id: str, dept: str) -> tuple[str, str, str | None]:
    """(source_uri, rel_path under data/raw/enterprise, None for CDC rows) for one location."""
    if source == "sharepoint":
        return f"sharepoint/{loc_id}", f"sharepoint/tree/{dept}/{loc_id}.md", None
    if source == "s3":
        return f"enterprise/s3/{dept}/{loc_id}.md", f"s3/{dept}/{loc_id}.md", None
    if source == "files_txt":
        return f"files/txt/{loc_id}.txt", f"files/txt/{loc_id}.txt", None
    if source == "files_eml":
        return f"files/eml/{loc_id}.eml", f"files/eml/{loc_id}.eml", None
    if source == "db":
        return f"supplier_note/{loc_id}", "", None
    if source == "pdf":
        return f"docs/{loc_id}.pdf", f"docs/{loc_id}.pdf", None
    return f"docs/{loc_id}.png", f"docs/{loc_id}.png", None


def _cdc_event(doc: Doc, loc_id: str, body: str) -> dict[str, Any]:
    return {
        "table": "supplier_note",
        "op": "insert",
        "lsn": "0/0",
        "updated_at": f"{doc.day.isoformat()}T09:00:00+00:00",
        "row": {
            "id": loc_id,
            "doc_id": doc.doc_id,
            "kind": doc.kind,
            "title": doc.title,
            "status": doc.status,
            "date": doc.day.isoformat(),
            "keys": " ".join(doc.keys) if doc.keys else "none",
            "body": body,
        },
    }


def _content(
    doc: Doc,
    source: str,
    body: str | None = None,
    doc_id: str | None = None,
    loc_id: str | None = None,
) -> tuple[bytes | None, Mapping[str, Any] | None]:
    """The bytes (or CDC event) that a location of this source stores for the document."""
    text = body if body is not None else doc.body
    if source in TEXT_SOURCES:
        return _doc_text(doc, text, doc_id).encode("ascii"), None
    if source == "files_eml":
        return render_eml(doc), None
    if source == "db":
        return None, _cdc_event(doc, loc_id or doc.doc_id, text)
    lines = _wrapped(_doc_text(doc, text, doc_id), 100 if source == "pdf" else 110)
    return (_pdf_bytes(lines) if source == "pdf" else _png_bytes(lines)), None


def _location(
    doc: Doc,
    loc_id: str,
    role: str,
    source: str,
    principals: Sequence[str],
    *,
    body: str | None = None,
    doc_id: str | None = None,
) -> Location:
    uri, rel, _ = _place(source, loc_id, doc.dept)
    data, event = _content(doc, source, body=body, doc_id=doc_id, loc_id=loc_id)
    return Location(
        loc_id=loc_id,
        doc_id=doc_id or doc.doc_id,
        role=role,
        source=source,
        system=SYSTEM_OF[source],
        source_uri=uri,
        rel_path=rel or None,
        principals=tuple(sorted(set(principals))),
        data=data,
        event=event,
        modified=f"{doc.day.isoformat()}T09:00:00Z",
    )


def _build_locations(
    docs: list[Doc], rng: random.Random, n_docs: int
) -> tuple[list[Location], dict[str, int]]:
    locations = [_location(doc, doc.doc_id, "primary", doc.source, _acl(doc)) for doc in docs]
    text_docs = [d for d in docs if d.source in TEXT_SOURCES and d.dept != "legal"]
    n_exact = round(EXACT_COPY_SHARE * n_docs)
    exact = rng.sample(text_docs, n_exact)
    for doc in exact:
        target = _pick(rng, [s for s in TEXT_SOURCES if s != doc.source])
        locations.append(
            _location(doc, f"{doc.doc_id}-C1", "copy", target, [*_acl(doc), "group:exec"])
        )
    n_near = round(NEAR_COPY_SHARE * n_docs)
    for doc, k in zip(rng.sample(docs, n_near), range(1, n_near + 1), strict=True):
        target = _pick(rng, TEXT_SOURCES)
        variant = near_body(doc.body, rng)
        locations.append(
            _location(doc, f"{doc.doc_id}-N{k}", "near", target, _acl(doc), body=variant)
        )
    n_hard = round(HARD_NEGATIVES_AT_DEFAULT * n_docs / DEFAULT_DOCS)
    base_text = [d for d in docs if d.source in TEXT_SOURCES]
    for doc, k in zip(rng.sample(base_text, n_hard), range(1, n_hard + 1), strict=True):
        hard_id = f"DOC-HN-{k:06d}"
        locations.append(
            _location(
                doc,
                hard_id,
                "hard",
                "files_txt",
                _acl(doc),
                body=hard_body(doc.body),
                doc_id=hard_id,
            )
        )
    counts = {"exact_copies": n_exact, "near_copies": n_near, "hard_negatives": n_hard}
    return locations, counts


def _sharepoint_pages(locations: Sequence[Location]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    sharepoint = [item for item in locations if item.source == "sharepoint"]
    for loc in sorted(sharepoint, key=lambda item: item.loc_id):
        digest = hashlib.sha256(loc.data or b"").hexdigest()
        items.append(
            {
                "id": loc.loc_id,
                "name": f"{loc.loc_id}.md",
                "lastModifiedDateTime": loc.modified,
                "eTag": f'"{digest[:16]}"',
                "file": {"mimeType": "text/markdown"},
                "parentReference": {
                    "path": f"/drives/ct-mock/root:/tree/{loc.rel_path.split('/')[2]}"
                    if loc.rel_path
                    else ""
                },
                "permissions": [{"principal": p} for p in loc.principals],
            }
        )
    pages: list[dict[str, Any]] = []
    chunks = [
        items[i : i + SHAREPOINT_PAGE_SIZE] for i in range(0, len(items), SHAREPOINT_PAGE_SIZE)
    ] or [[]]
    for number, chunk in enumerate(chunks, start=1):
        page: dict[str, Any] = {"@odata.context": "ct-mock delta", "value": chunk}
        if number < len(chunks):
            page["@odata.nextLink"] = f"{GRAPH_BASE}?$skiptoken={number + 1}"
        else:
            page["@odata.deltaLink"] = f"{GRAPH_BASE}?$deltatoken=final"
        pages.append(page)
    return pages


def _tables(snapshot: Snapshot, root: Path) -> list[dict[str, Any]]:
    """Write the three tables and return their ACL rows."""
    tables = root / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    scorecard = io.StringIO()
    writer = csv.writer(scorecard, lineterminator="\n")
    writer.writerow(["vendor_code", "name", "rating", "blocked_for_invoices"])
    for supplier in sorted(snapshot.suppliers, key=lambda s: s.vendor_code):
        writer.writerow(
            [
                supplier.vendor_code,
                supplier.name,
                supplier.rating or "",
                str(supplier.blocked).lower(),
            ]
        )
    (tables / "supplier_scorecard.csv").write_bytes(scorecard.getvalue().encode("ascii"))

    holds = io.StringIO()
    writer = csv.writer(holds, lineterminator="\n")
    writer.writerow(
        ["invoice_id", "supplier_invoice_no", "supplier_id", "amount_eur", "status", "hold_comment"]
    )
    for invoice in sorted((i for i in snapshot.invoices if i.on_hold), key=lambda i: i.id):
        writer.writerow(
            [
                invoice.id,
                invoice.supplier_invoice_no or "",
                invoice.supplier_id,
                f"{invoice.amount:.2f}",
                invoice.status,
                invoice.hold_comment or "",
            ]
        )
    (tables / "invoice_holds.csv").write_bytes(holds.getvalue().encode("ascii"))

    from openpyxl import Workbook  # type: ignore[import-untyped]  # no bundled stubs

    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise CorpusError("the workbook has no sheet")
    sheet.title = "po_summary"
    sheet.append(["document_no", "supplier_id", "status", "grand_total_eur"])
    for po in sorted(snapshot.purchase_orders, key=lambda p: p.document_no):
        sheet.append([po.document_no, po.supplier_id, po.status, float(po.total)])
    workbook.properties.created = datetime(2026, 1, 1, tzinfo=UTC)
    workbook.properties.modified = datetime(2026, 1, 1, tzinfo=UTC)
    buffer = io.BytesIO()
    workbook.save(buffer)
    (tables / "po_summary.xlsx").write_bytes(buffer.getvalue())

    return [
        {
            "source_system": "tabular",
            "source_uri": "tables/supplier_scorecard.csv",
            "principals": ["group:procurement", "group:finance"],
        },
        {
            "source_system": "tabular",
            "source_uri": "tables/invoice_holds.csv",
            "principals": ["group:finance", "role:ap_clerk", "role:ap_manager"],
        },
        {
            "source_system": "tabular",
            "source_uri": "tables/po_summary.xlsx",
            "principals": ["group:procurement", "group:finance"],
        },
    ]


def _clear(root: Path) -> None:
    for name in ("sharepoint", "s3", "files", "docs", "tables", "db"):
        shutil.rmtree(root / name, ignore_errors=True)
    for name in ("acl.jsonl", "questions.jsonl"):
        (root / name).unlink(missing_ok=True)


def _write(
    root: Path,
    locations: Sequence[Location],
    table_acl: list[dict[str, Any]],
    questions: list[dict[str, Any]],
) -> int:
    for loc in locations:
        if loc.rel_path and loc.data is not None:
            target = root / loc.rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(loc.data)
    delta = root / "sharepoint/delta"
    delta.mkdir(parents=True, exist_ok=True)
    for number, page in enumerate(_sharepoint_pages(locations), start=1):
        (delta / f"page-{number:04d}.json").write_text(
            json.dumps(page, sort_keys=True, ensure_ascii=True, indent=1) + "\n", encoding="ascii"
        )
    cdc = [loc for loc in sorted(locations, key=lambda item: item.loc_id) if loc.event is not None]
    (root / "db").mkdir(parents=True, exist_ok=True)
    with (root / "db/changes.jsonl").open("w", encoding="ascii", newline="\n") as handle:
        for position, loc in enumerate(cdc, start=1):
            event = dict(loc.event or {})
            event["lsn"] = f"0/{position:08X}"
            handle.write(
                json.dumps(event, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"
            )
    acl_rows = [
        {
            "source_system": loc.system,
            "source_uri": loc.source_uri,
            "principals": list(loc.principals),
        }
        for loc in locations
    ] + table_acl
    acl_rows.sort(key=lambda row: (row["source_system"], row["source_uri"]))
    with (root / "acl.jsonl").open("w", encoding="ascii", newline="\n") as handle:
        for row in acl_rows:
            handle.write(json.dumps(row, sort_keys=True, ensure_ascii=True) + "\n")
    with (root / "questions.jsonl").open("w", encoding="ascii", newline="\n") as handle:
        for question in questions:
            handle.write(json.dumps(question, sort_keys=True, ensure_ascii=True) + "\n")
    return len(acl_rows)


def build_corpus(
    out: Path,
    snapshot: Snapshot,
    *,
    n_docs: int = DEFAULT_DOCS,
    seed: int = SEED,
    users: Mapping[str, UserAccess],
    hold_vendors: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Write the corpus into `out` (replacing its generated folders) and return a summary.

    `hold_vendors` overrides the suppliers of the on-hold questions (default: the seeded five).
    """
    if not snapshot.suppliers:
        raise CorpusError("the snapshot has no suppliers: nothing to cite")
    from ct_knowledge.corpus.questions import SEEDED_HOLD_VENDORS, build_questions

    rng = random.Random(seed)  # noqa: S311 (seeded synthetic data, not security)
    quotas = plan_quotas(n_docs)
    sources = [name for name in QUOTA_ORDER for _ in range(quotas[name])]
    rng.shuffle(sources)
    pools = _pools(snapshot)
    docs = [
        replace(_make_doc(number, rng, snapshot, pools), source=sources[number - 1])
        for number in range(1, n_docs + 1)
    ]
    locations, counts = _build_locations(docs, rng, n_docs)
    doc_acl: dict[str, set[str]] = {}
    for loc in locations:
        doc_acl.setdefault(loc.doc_id, set()).update(loc.principals)
    frozen_acl = {doc_id: frozenset(principals) for doc_id, principals in doc_acl.items()}
    vendors = SEEDED_HOLD_VENDORS if hold_vendors is None else tuple(hold_vendors)
    questions = build_questions(docs, snapshot, frozen_acl, users, rng, vendors)
    _clear(out)
    out.mkdir(parents=True, exist_ok=True)
    table_acl = _tables(snapshot, out)
    locations_written = _write(out, locations, table_acl, questions)
    return {
        "out": str(out),
        "seed": seed,
        "documents": n_docs,
        "locations": locations_written,
        "by_source": quotas,
        "exact_copies": counts["exact_copies"],
        "near_copies": counts["near_copies"],
        "hard_negatives": counts["hard_negatives"],
        "questions": len(questions),
    }


def _connect() -> Any:
    from ct_dataplane.db import connect, settings

    return connect(settings())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ct_knowledge.corpus", description=__doc__.splitlines()[0]
    )
    parser.add_argument("--out", type=Path, default=ENTERPRISE_DIR)
    parser.add_argument("--docs", type=int, default=DEFAULT_DOCS)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)
    conn = _connect()
    try:
        conn.read_only = True
        snapshot = read_snapshot(conn, seed=args.seed)
    finally:
        conn.close()
    users = load_users(CONFIG_DIR / "principals.json")
    summary = build_corpus(args.out, snapshot, n_docs=args.docs, seed=args.seed, users=users)
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    return 0
