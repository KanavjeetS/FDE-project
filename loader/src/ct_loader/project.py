"""Projection driver on the host: the input file for ERPNext and the ingest of its mapping (Phase 3,
task 3.19; spec section 8).

Stages, run by `python -m ct_loader.project --stage ...` (the Makefile wires them in task 3.21):

  input        build data/work/projection/input.jsonl from sample.jsonl and ont (this file)
  masters      bench ct_hooks.projection.masters.run   (inside the backend container)
  transactions bench ct_hooks.projection.run.run       (inside the backend container)
  backfill     bench ct_hooks.projection.backfill.run  (inside the backend container)
  ingest       write ont.external_id and ont.*.erp_name from erp-out/<load id>/mapping.jsonl
  all          input, masters, transactions, backfill, ingest

Exit codes: 0 done; 2 a refusal or a missing input; 4 the decisions or the mapping disagree with
the sample or with ont (spec 8.1: the counts must equal the manifest).

The window rules are window.py (the same as the sampler's). Every decision of a PO is compared
with its manifest line, so a mismatch is found before the file is written. Each document is
written with the values of its own event; nothing here touches ERPNext directly.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import subprocess
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Final

from ct_loader import runlog, sample
from ct_loader.db import connect_loader, new_load_id
from ct_loader.diskguard import DiskError, require_free
from ct_loader.runlog import TableCounts, format_counts
from ct_loader.settings import REPO_ROOT, RuleSettings
from ct_loader.settings import load as load_settings
from ct_loader.synth.common import apply_updates
from ct_loader.upsert import hash_row
from ct_loader.window import Decision, decide_gr, decide_inv, decide_pay

STEP: Final[str] = "project"
ABBR: Final[str] = "C0"  # the company abbreviation of ct_hooks.projection.bootstrap (ABBR)
DOMAIN: Final[str] = "bpi.example"
NAME_MAX: Final[int] = 140
NO_ITEM_KEY: Final[str] = "mat.none"
NO_ITEM_NAME: Final[str] = "Unspecified material"
NO_ITEM_CODE: Final[str] = "MAT-UNSPECIFIED"
RANK: Final[dict[str, int]] = {"po": 0, "gr": 1, "inv": 2, "pay": 3}
WORK_DIR: Final[Path] = REPO_ROOT / "data" / "work"
PROJECTION_DIR: Final[Path] = WORK_DIR / "projection"
INPUT_PATH: Final[Path] = PROJECTION_DIR / "input.jsonl"
SAMPLE_PATH: Final[Path] = WORK_DIR / "sample.jsonl"
ERP_OUT: Final[Path] = WORK_DIR / "erp-out"
MAPPING_NAME: Final[str] = "mapping.jsonl"
CONTAINER_INPUT: Final[str] = "/ct/work/projection/input.jsonl"
CONTAINER_OUT: Final[str] = "/ct/out"
DEFAULT_SITE: Final[str] = "golden.localhost"
MIN_FREE_GB: Final[int] = 15
BENCH_TIMEOUT_S: Final[int] = 6 * 3600
COMPOSE: Final[tuple[str, ...]] = (
    "docker",
    "compose",
    "--env-file",
    ".env",
    "-f",
    "infra/docker-compose.yml",
    "--profile",
    "core",
    "--profile",
    "erp",
)
MASTERS_METHOD: Final[str] = "ct_hooks.projection.masters.run"
RUN_METHOD: Final[str] = "ct_hooks.projection.run.run"
BACKFILL_METHOD: Final[str] = "ct_hooks.projection.backfill.run"
STAGES: Final[tuple[str, ...]] = ("input", "masters", "transactions", "backfill", "ingest", "all")
KINDS: Final[dict[str, tuple[str, str]]] = {
    "po": ("Purchase Order", "purchase_order"),
    "gr": ("Purchase Receipt", "goods_receipt"),
    "inv": ("Purchase Invoice", "invoice"),
    "pay": ("Payment Entry", "payment"),
}
ERP_NAME_TABLES: Final[tuple[str, ...]] = ("purchase_order", "goods_receipt", "invoice")
TABLE_TYPE: Final[dict[str, str]] = {
    "purchase_order": "PurchaseOrder",
    "goods_receipt": "GoodsReceipt",
    "invoice": "Invoice",
}
CENT: Final[Decimal] = Decimal("0.01")


class ProjectError(Exception):
    """A refusal, with the exit code the command line returns (2 unless stated)."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


# -- directory of the input: what the ERPNext side needs from ont ----------------------------------


@dataclass(frozen=True)
class PoDetail:
    grand_total: Decimal
    supplier_id: str
    created_by_id: str | None


@dataclass(frozen=True)
class PoItemDetail:
    po_id: str
    material_id: str | None
    quantity: int | None
    net: Decimal
    unit_price: Decimal | None
    promised: date | None


@dataclass(frozen=True)
class InvoiceDetail:
    supplier_id: str
    bill_no: str | None
    due_date: date | None
    on_hold: bool
    hold_comment: str | None


@dataclass(frozen=True)
class Details:
    """The ont rows the input needs beyond the window facts, keyed by ont id."""

    pos: Mapping[str, PoDetail] = field(default_factory=dict)
    items: Mapping[str, PoItemDetail] = field(default_factory=dict)
    materials: Mapping[str, str] = field(default_factory=dict)  # material id -> spend area text
    suppliers: Mapping[str, tuple[str, str]] = field(default_factory=dict)  # id -> (code, name)
    employees: Mapping[str, str] = field(default_factory=dict)  # id -> user code
    performed_by: Mapping[str, str] = field(default_factory=dict)  # gr/inv/pay key -> employee id
    invoices: Mapping[str, InvoiceDetail] = field(default_factory=dict)


PO_SQL: Final[str] = (
    "SELECT po.id, po.grand_total_eur, po.supplier_id, po.created_by_id "
    "FROM ont.purchase_order AS po WHERE po.id = ANY(%(po)s)"
)
ITEM_SQL: Final[str] = (
    "SELECT i.id, i.purchase_order_id, i.material_id, i.quantity, i.net_value_eur, "
    "i.unit_price_eur, i.promised_date FROM ont.po_item AS i "
    "WHERE i.purchase_order_id = ANY(%(po)s)"
)
MATERIAL_SQL: Final[str] = "SELECT m.id, m.spend_area_text FROM ont.material AS m"
SUPPLIER_SQL: Final[str] = "SELECT s.id, s.vendor_code, s.name FROM ont.supplier AS s"
EMPLOYEE_SQL: Final[str] = "SELECT e.id, e.user_code FROM ont.employee AS e"
GR_EVENT_SQL: Final[str] = (
    "SELECT g.id, ev.performed_by_id FROM ont.goods_receipt AS g "
    "JOIN ont.po_item AS i ON i.id = g.po_item_id "
    "JOIN ont.process_event AS ev ON ev._src_system = g._src_system "
    "AND ev._src_record_id = g._src_record_id WHERE i.purchase_order_id = ANY(%(po)s)"
)
INV_DETAIL_SQL: Final[str] = (
    "SELECT v.id, ev.performed_by_id, v.supplier_id, v.supplier_invoice_no, v.due_date, "
    "v.on_hold, v.hold_comment FROM ont.invoice AS v "
    "JOIN ont.po_item AS i ON i.id = v.po_item_id "
    "JOIN ont.process_event AS ev ON ev._src_system = v._src_system "
    "AND ev._src_record_id = v._src_record_id WHERE i.purchase_order_id = ANY(%(po)s)"
)
PAY_EVENT_SQL: Final[str] = (
    "SELECT p.id, ev.performed_by_id FROM ont.payment AS p "
    "JOIN ont.invoice AS v ON v.id = p.invoice_id "
    "JOIN ont.po_item AS i ON i.id = v.po_item_id "
    "JOIN ont.process_event AS ev ON ev._src_system = p._src_system "
    "AND ev._src_record_id = p._src_record_id WHERE i.purchase_order_id = ANY(%(po)s)"
)


def fetch_details(conn: Any, keys: Sequence[str]) -> Details:
    """The ont rows of the given POs and of their directories (one statement per kind)."""
    params = {"po": list(keys)}
    pos = {
        row[0]: PoDetail(Decimal(row[1]), str(row[2]), None if row[3] is None else str(row[3]))
        for row in conn.execute(PO_SQL, params).fetchall()
    }
    items = {
        row[0]: PoItemDetail(
            po_id=str(row[1]),
            material_id=None if row[2] is None else str(row[2]),
            quantity=row[3],
            net=Decimal(row[4]),
            unit_price=None if row[5] is None else Decimal(row[5]),
            promised=row[6],
        )
        for row in conn.execute(ITEM_SQL, params).fetchall()
    }
    materials = {row[0]: str(row[1]) for row in conn.execute(MATERIAL_SQL).fetchall()}
    suppliers = {
        row[0]: (str(row[1]), str(row[2])) for row in conn.execute(SUPPLIER_SQL).fetchall()
    }
    employees = {row[0]: str(row[1]) for row in conn.execute(EMPLOYEE_SQL).fetchall()}
    performed_by: dict[str, str] = {}
    for row in conn.execute(GR_EVENT_SQL, params).fetchall():
        performed_by[row[0]] = str(row[1])
    invoices: dict[str, InvoiceDetail] = {}
    for row in conn.execute(INV_DETAIL_SQL, params).fetchall():
        performed_by[row[0]] = str(row[1])
        invoices[row[0]] = InvoiceDetail(
            supplier_id=str(row[2]),
            bill_no=row[3],
            due_date=row[4],
            on_hold=bool(row[5]),
            hold_comment=row[6],
        )
    for row in conn.execute(PAY_EVENT_SQL, params).fetchall():
        performed_by[row[0]] = str(row[1])
    return Details(
        pos=pos,
        items=items,
        materials=materials,
        suppliers=suppliers,
        employees=employees,
        performed_by=performed_by,
        invoices=invoices,
    )


# -- pure helpers ----------------------------------------------------------------------------------


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _ts(value: datetime) -> str:
    return _utc(value).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _day(value: datetime) -> date:
    return _utc(value).date()


def email_for(user_code: str) -> str:
    """`<user code>@bpi.example`: lower case; any character outside [a-z0-9._-] becomes `-`."""
    local = "".join(
        ch if ch in "abcdefghijklmnopqrstuvwxyz0123456789._-" else "-" for ch in user_code.lower()
    )
    return f"{local}@{DOMAIN}"


def item_code(material_id: str | None) -> str:
    """`MAT-` and 16 hex digits of the sha256 of the material id; a placeholder for no material."""
    if material_id is None:
        return NO_ITEM_CODE
    return "MAT-" + hashlib.sha256(material_id.encode("utf-8")).hexdigest()[:16].upper()


def item_name(spend_area: str | None) -> str:
    """The spend area text, at most 140 characters; the placeholder name when there is none."""
    if spend_area is None or not spend_area.strip():
        return NO_ITEM_NAME
    return spend_area[:NAME_MAX]


def _rate(item: PoItemDetail) -> Decimal:
    if item.unit_price is not None:
        return item.unit_price
    if not item.quantity:
        raise ProjectError(f"PO item {item.po_id} has no quantity to price")
    return (item.net / Decimal(item.quantity)).quantize(CENT, rounding=ROUND_HALF_UP)


# -- decisions per PO (the window rules, with the documents kept) ----------------------------------


@dataclass(frozen=True)
class Decided:
    grs: list[tuple[sample.GrFact, Decision]]
    invs: list[tuple[sample.InvFact, Decision]]
    pays: list[tuple[sample.PayFact, Decision]]


def decide(po: sample.PoRow, facts: sample.PoFacts, settings: RuleSettings) -> Decided:
    """Apply window.py to the PO's documents in the sampler's order (spec 5.1)."""
    cutover = settings.cutover
    po_date = _day(po.created_at)
    qty_by_item = {item.id: item.quantity for item in facts.items}
    grs = [
        (gr, decide_gr(gr.posted_at, gr.ts_quality, gr.quantity, po_date, True, cutover))
        for gr in sorted(facts.grs, key=lambda g: (g.posted_at, g.event_id))
    ]
    invs = [
        (
            inv,
            decide_inv(
                inv.posted_at,
                inv.ts_quality,
                inv.status,
                inv.amount,
                qty_by_item.get(inv.item_id) or 0,
                po_date,
                True,
                cutover,
            ),
        )
        for inv in sorted(facts.invs, key=lambda v: (v.posted_at, v.event_id))
    ]
    included = {inv.key: decision.include for inv, decision in invs}
    posted = {inv.key: inv.posted_at for inv in facts.invs}
    remaining = {inv.key: inv.amount for inv in facts.invs}
    pays: list[tuple[sample.PayFact, Decision]] = []
    for pay in sorted(facts.pays, key=lambda p: (p.cleared_at, p.event_id)):
        left = remaining.get(pay.invoice_key, Decimal(0))
        decision = decide_pay(
            pay.cleared_at,
            pay.ts_quality,
            pay.amount,
            included.get(pay.invoice_key, False),
            posted.get(pay.invoice_key, pay.cleared_at),
            left,
            cutover,
        )
        if decision.include and decision.amount is not None:
            remaining[pay.invoice_key] = left - decision.amount
        pays.append((pay, decision))
    return Decided(grs=grs, invs=invs, pays=pays)


def _tally(decided: Decided) -> tuple[dict[str, int], dict[str, dict[Any, int]]]:
    """The manifest's `expected` and `skipped` for one PO, computed from the decisions."""
    gr_skip = Counter(d.reason for _, d in decided.grs if not d.include)
    inv_skip = Counter(d.reason for _, d in decided.invs if not d.include)
    pay_skip = Counter(d.reason for _, d in decided.pays if not d.include)
    inv_ok = [d for _, d in decided.invs if d.include]
    expected = {
        "gr": sum(1 for _, d in decided.grs if d.include),
        "inv_po": sum(1 for d in inv_ok if d.po_link),
        "inv_no_po": sum(1 for d in inv_ok if not d.po_link),
        "pay": sum(1 for _, d in decided.pays if d.include),
    }
    skipped = {
        "gr": dict(sorted(gr_skip.items())),
        "inv": dict(sorted(inv_skip.items())),
        "pay": dict(sorted(pay_skip.items())),
    }
    return expected, skipped


def _check_manifest(po_key: str, decided: Decided, line: Mapping[str, Any]) -> None:
    expected, skipped = _tally(decided)
    if line.get("expected") != expected or line.get("skipped") != skipped:
        raise ProjectError(f"the decisions for {po_key} differ from sample.jsonl", exit_code=4)


# -- assembly of the input file --------------------------------------------------------------------


@dataclass(frozen=True)
class Assembled:
    lines: list[bytes]
    counts: dict[str, int]


class _Users:
    """The owners of the documents: employee id -> email. Two employees may not share an email."""

    def __init__(self, details: Details) -> None:
        self.details = details
        self.email: dict[str, str] = {}

    def user(self, employee: str) -> str:
        if employee not in self.email:
            code = self.details.employees.get(employee)
            if code is None:
                raise ProjectError(f"employee {employee} is missing from the directory")
            self.email[employee] = email_for(code)
        return employee

    def performer(self, key: str) -> str:
        employee = self.details.performed_by.get(key)
        if employee is None:
            raise ProjectError(f"{key} has no performer in the directory")
        return self.user(employee)


def _item(details: Details, key: str) -> PoItemDetail:
    item = details.items.get(key)
    if item is None:
        raise ProjectError(f"PO item {key} is missing from the directory")
    return item


def _invoice(details: Details, key: str) -> InvoiceDetail:
    invoice = details.invoices.get(key)
    if invoice is None:
        raise ProjectError(f"invoice {key} is missing from the directory")
    return invoice


def _line(obj: Mapping[str, Any]) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def assemble(
    pos: Sequence[sample.PoRow],
    facts: Mapping[str, sample.PoFacts],
    details: Details,
    manifest: Mapping[str, Mapping[str, Any]],
    settings: RuleSettings,
    load_id: str,
    sample_sha256: str,
) -> Assembled:
    """The lines of the input file (spec 7.3 order). Pure: every decision is checked against the
    manifest line of its PO first, so a difference is refused before anything is written."""
    items_of: dict[str, list[tuple[str, PoItemDetail]]] = defaultdict(list)
    for item_key, item in details.items.items():
        items_of[item.po_id].append((item_key, item))
    users = _Users(details)
    documents: list[tuple[datetime, int, str, dict[str, Any]]] = []
    suppliers_used: set[str] = set()
    materials_used: set[str] = set()
    no_item = False
    counts: Counter[str] = Counter()

    for po in sorted(pos, key=lambda row: row.key):
        decided = decide(po, facts.get(po.key, sample.PoFacts()), settings)
        _check_manifest(po.key, decided, manifest[po.key])
        head = details.pos.get(po.key)
        if head is None:
            raise ProjectError(f"purchase order {po.key} is missing from the directory")
        if head.created_by_id is None:
            raise ProjectError(f"purchase order {po.key} has no creator")
        po_date = _day(po.created_at)
        owner = users.user(head.created_by_id)
        suppliers_used.add(head.supplier_id)
        lines_out: list[dict[str, str]] = []
        for item_key, item in sorted(items_of.get(po.key, []), key=lambda pair: pair[0]):
            if item.material_id is None:
                no_item = True
            else:
                materials_used.add(item.material_id)
            lines_out.append(
                {
                    "key": item_key,
                    "item": item.material_id or NO_ITEM_KEY,
                    "qty": str(item.quantity),
                    "rate": str(_rate(item)),
                    "amount": str(item.net),
                    "schedule_date": max(item.promised or po_date, po_date).isoformat(),
                }
            )
        documents.append(
            (
                po.created_at,
                RANK["po"],
                po.key,
                {
                    "t": "po",
                    "key": po.key,
                    "ts": _ts(po.created_at),
                    "date": po_date.isoformat(),
                    "supplier": head.supplier_id,
                    "owner": owner,
                    "grand_total": str(head.grand_total),
                    "items": lines_out,
                },
            )
        )
        counts["po"] += 1
        counts.update(_skip_counts(decided))
        for gr, decision in decided.grs:
            if not decision.include:
                continue
            item = _item(details, gr.item_id)
            documents.append(
                (
                    gr.posted_at,
                    RANK["gr"],
                    gr.key,
                    {
                        "t": "gr",
                        "key": gr.key,
                        "ts": _ts(gr.posted_at),
                        "po": po.key,
                        "poi": gr.item_id,
                        "qty": str(decision.qty),
                        "rate": str(_rate(item)),
                        "owner": users.performer(gr.key),
                    },
                )
            )
            counts["gr"] += 1
        for inv, decision in decided.invs:
            if not decision.include:
                continue
            invoice = _invoice(details, inv.key)
            suppliers_used.add(invoice.supplier_id)
            if decision.po_link:
                po_key: str | None = po.key
                poi: str | None = inv.item_id
            else:
                po_key, poi = None, None
                no_item = True
            documents.append(
                (
                    inv.posted_at,
                    RANK["inv"],
                    inv.key,
                    {
                        "t": "inv",
                        "key": inv.key,
                        "ts": _ts(inv.posted_at),
                        "po": po_key,
                        "poi": poi,
                        "supplier": invoice.supplier_id,
                        "bill_no": invoice.bill_no or inv.key,
                        "qty": str(decision.qty),
                        "rate": str(decision.rate),
                        "amount": str(decision.amount),
                        "due_date": (invoice.due_date or _day(inv.posted_at)).isoformat(),
                        "on_hold": invoice.on_hold,
                        "hold_comment": invoice.hold_comment,
                        "owner": users.performer(inv.key),
                    },
                )
            )
            counts["inv"] += 1
        for pay, decision in decided.pays:
            if not decision.include:
                continue
            documents.append(
                (
                    pay.cleared_at,
                    RANK["pay"],
                    pay.key,
                    {
                        "t": "pay",
                        "key": pay.key,
                        "ts": _ts(pay.cleared_at),
                        "inv": pay.invoice_key,
                        "amount": str(decision.amount),
                        "owner": users.performer(pay.key),
                    },
                )
            )
            counts["pay"] += 1

    masters = _masters(details, suppliers_used, materials_used, no_item, users)
    counts["user"] = len(masters["user"])
    counts["supplier"] = len(masters["supplier"])
    counts["item"] = len(masters["item"])
    documents.sort(key=lambda entry: (_utc(entry[0]), entry[1], entry[2]))
    meta = {
        "t": "meta",
        "version": 1,
        "company": settings.company,
        "abbr": ABBR,
        "cutover": _utc(settings.cutover).date().isoformat(),
        "load_id": load_id,
        "sample_sha256": sample_sha256,
        "counts": {
            kind: counts[kind] for kind in ("po", "gr", "inv", "pay", "user", "supplier", "item")
        },
    }
    lines = [
        _line(meta),
        *(_line(record) for record in masters["user"]),
        *(_line(record) for record in masters["supplier"]),
        *(_line(record) for record in masters["item"]),
        *(_line(record) for _, _, _, record in documents),
    ]
    return Assembled(lines=lines, counts=dict(sorted(counts.items())))


def _skip_counts(decided: Decided) -> Counter[str]:
    counts: Counter[str] = Counter()
    for kind, pairs in (("gr", decided.grs), ("inv", decided.invs), ("pay", decided.pays)):
        for _, decision in pairs:
            if not decision.include:
                counts[f"skipped.{kind}.{decision.reason}"] += 1
    return counts


def _masters(
    details: Details,
    suppliers_used: set[str],
    materials_used: set[str],
    no_item: bool,
    users: _Users,
) -> dict[str, list[dict[str, str]]]:
    """Users (owners only), suppliers and items the documents name, each sorted by key."""
    emails: dict[str, str] = {}
    user_records: list[dict[str, str]] = []
    for employee in sorted(users.email):
        email = users.email[employee]
        if email in emails:
            raise ProjectError("two users share the same email in the input")
        emails[email] = employee
        user_records.append(
            {"t": "user", "key": employee, "email": email, "full_name": details.employees[employee]}
        )
    supplier_records: list[dict[str, str]] = []
    for supplier in sorted(suppliers_used):
        found = details.suppliers.get(supplier)
        if found is None:
            raise ProjectError(f"supplier {supplier} is missing from the directory")
        supplier_records.append(
            {"t": "supplier", "key": supplier, "code": found[0], "name": found[1]}
        )
    item_records: list[dict[str, str]] = []
    for material in sorted(materials_used):
        spend = details.materials.get(material)
        if spend is None:
            raise ProjectError(f"material {material} is missing from the directory")
        item_records.append(
            {"t": "item", "key": material, "code": item_code(material), "name": item_name(spend)}
        )
    if no_item:
        item_records.append(
            {"t": "item", "key": NO_ITEM_KEY, "code": NO_ITEM_CODE, "name": NO_ITEM_NAME}
        )
    item_records.sort(key=lambda record: record["key"])
    return {"user": user_records, "supplier": supplier_records, "item": item_records}


def build_input(
    conn: Any,
    *,
    sample: Path | None,
    settings: RuleSettings,
    load_id: str,
    out: Path,
) -> dict[str, int]:
    """Write the projection input for the sampled POs (sha256 checked); return the counts."""
    path = sample
    if path is None or not path.exists():
        raise ProjectError(f"{SAMPLE_PATH.name} is missing: run the sampler first")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    sidecar = path.with_suffix(".sha256")
    words = sidecar.read_text(encoding="utf-8").split() if sidecar.exists() else []
    if not words or words[0] != digest:
        raise ProjectError("sample.jsonl does not match its sha256 sidecar")
    manifest = {
        row["po"]: row
        for row in (json.loads(line) for line in data.decode("ascii").splitlines() if line.strip())
    }
    # The sampler read the population with its forced (planted) POs, some of another company
    # (ADR-17 item 2); the same read here, so every other population rule still applies to them.
    population = {
        row.key: row for row in sample_module().population(conn, settings, frozenset(manifest))
    }
    absent = [key for key in manifest if key not in population]
    if absent:
        raise ProjectError(f"{len(absent)} sample PO(s) are outside the population")
    pos = [population[key] for key in sorted(manifest)]
    facts = sample_module().load_facts(conn, pos)
    details = fetch_details(conn, sorted(manifest))
    built = assemble(pos, facts, details, manifest, settings, load_id, digest)
    body = b"".join(built.lines)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    out.with_suffix(".sha256").write_text(
        f"{hashlib.sha256(body).hexdigest()}  {out.name}\n", encoding="utf-8"
    )
    return built.counts


def sample_module() -> Any:
    """The sampler module (kept as a function so the stages can be tested with fakes)."""
    return sample


# -- ingest of the mapping -------------------------------------------------------------------------


@dataclass(frozen=True)
class MapLine:
    key: str
    doctype: str
    name: str
    table: str


def _read_mapping(path: Path) -> list[MapLine]:
    if not path.exists():
        raise ProjectError(f"mapping file {path} is missing: run the transactions stage first")
    lines: list[MapLine] = []
    seen: set[str] = set()
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            entry = json.loads(raw)
        except ValueError as error:
            raise ProjectError(f"mapping line {number} is not JSON") from error
        for label in ("key", "doctype", "name"):
            value = entry.get(label)
            if not isinstance(value, str) or not value.strip():
                raise ProjectError(f"mapping line {number}: {label} must be a non-empty string")
        key, doctype, name = entry["key"], entry["doctype"], entry["name"]
        prefix = key.split(".", 1)[0]
        if prefix not in KINDS:
            raise ProjectError(f"mapping line {number}: unknown key prefix {prefix}")
        expected_doctype, table = KINDS[prefix]
        if doctype != expected_doctype:
            raise ProjectError(
                f"mapping line {number}: doctype {doctype} does not match the key prefix"
            )
        if key in seen:
            raise ProjectError(f"mapping line {number}: key {key} appears twice")
        seen.add(key)
        lines.append(MapLine(key=key, doctype=doctype, name=name, table=table))
    return lines


INSERT_EXTERNAL_SQL: Final[str] = (
    "INSERT INTO ont.external_id (object_key, object_type, system, external_type, external_name, "
    "_load_id, _loaded_at) VALUES (%(key)s, %(table)s, 'erpnext', %(doctype)s, %(name)s, "
    "%(load_id)s, %(loaded_at)s) ON CONFLICT DO NOTHING"
)


def _external_ids(
    cur: Any, lines: Sequence[MapLine], load_id: str, loaded_at: datetime
) -> TableCounts:
    cur.execute(
        "SELECT object_key, external_type, external_name FROM ont.external_id "
        "WHERE system = 'erpnext'"
    )
    mapped: dict[tuple[str, str], str] = {}
    claimed: dict[tuple[str, str], str] = {}
    for key, doctype, name in cur.fetchall():
        mapped[(key, doctype)] = name
        claimed[(doctype, name)] = key
    inserted = 0
    unchanged = 0
    for line in lines:
        known = mapped.get((line.key, line.doctype))
        if known is not None:
            if known != line.name:
                raise ProjectError(f"{line.key} is mapped to another name", exit_code=4)
            unchanged += 1
            continue
        owner = claimed.get((line.doctype, line.name))
        if owner is not None and owner != line.key:
            raise ProjectError(f"{line.name} is mapped to another key", exit_code=4)
        cur.execute(
            INSERT_EXTERNAL_SQL,
            {
                "key": line.key,
                "table": line.table,
                "doctype": line.doctype,
                "name": line.name,
                "load_id": load_id,
                "loaded_at": loaded_at,
            },
        )
        inserted += cur.rowcount
        mapped[(line.key, line.doctype)] = line.name
        claimed[(line.doctype, line.name)] = line.key
    return TableCounts(inserted=inserted, updated=0, unchanged=unchanged)


def _erp_names(
    cur: Any, table: str, names: Mapping[str, str], load_id: str, loaded_at: datetime
) -> TableCounts:
    """Set erp_name of the mapped rows (the hash is recomputed); refuse a row with another name."""
    if not names:
        return TableCounts(inserted=0, updated=0, unchanged=0)
    # The table is one of ERP_NAME_TABLES (a fixed tuple); the ids are parameters.
    cur.execute(
        f"SELECT * FROM ont.{table} WHERE id = ANY(%(ids)s)",  # noqa: S608
        {"ids": list(names)},
    )
    columns = [column.name for column in cur.description]
    changing: list[tuple[str, dict[str, object]]] = []
    equal = 0
    for values_row in cur.fetchall():
        values: dict[str, Any] = dict(zip(columns, values_row, strict=True))
        key = str(values["id"])
        wanted = names[key]
        current = values["erp_name"]
        if current is not None and current != wanted:
            raise ProjectError(f"{key} already has an ERPNext name", exit_code=4)
        if current == wanted:
            equal += 1
            continue
        values["erp_name"] = wanted
        digest = hash_row(TABLE_TYPE[table], values)
        changing.append((key, {"erp_name": wanted, "_ont_hash": digest}))
    if not changing:
        return TableCounts(inserted=0, updated=0, unchanged=equal)
    written = apply_updates(
        cur,
        table=f"ont.{table}",
        columns=("erp_name",),
        rows=changing,
        load_id=load_id,
        loaded_at=loaded_at,
    )
    return TableCounts(inserted=0, updated=written.updated, unchanged=written.unchanged + equal)


def ingest_mapping(
    conn: Any, *, mapping: Path, load_id: str, loaded_at: datetime
) -> dict[str, TableCounts]:
    """Record the ERPNext names of the projected documents (external ids and erp_name)."""
    lines = _read_mapping(mapping)
    digest = hashlib.sha256(mapping.read_bytes()).hexdigest()
    cur = conn.cursor()
    try:
        runlog.start(conn, step=STEP, load_id=load_id, started_at=loaded_at, file_sha256=digest)
        counts: dict[str, TableCounts] = {
            "ont.external_id": _external_ids(cur, lines, load_id, loaded_at),
        }
        for table in ERP_NAME_TABLES:
            names = {line.key: line.name for line in lines if line.table == table}
            counts[f"ont.{table}"] = _erp_names(cur, table, names, load_id, loaded_at)
        runlog.finish(conn, load_id=load_id, status="ok", counts=counts, finished_at=loaded_at)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return counts


# -- bench and the command line --------------------------------------------------------------------


def _parse_return(method: str, stdout: str) -> dict[str, Any]:
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise ProjectError(f"bench {method} printed no return value")
    text = lines[-1]
    try:
        value: Any = json.loads(text)
    except ValueError:
        try:
            value = ast.literal_eval(text)
        except (ValueError, SyntaxError, TypeError):
            raise ProjectError(f"bench {method} printed no return value") from None
    if not isinstance(value, dict):
        raise ProjectError(f"bench {method} did not return a dict")
    return value


def bench(
    site: str,
    method: str,
    kwargs: Mapping[str, object],
    *,
    compose: Sequence[str] = COMPOSE,
) -> dict[str, Any]:
    """Run `bench --site SITE execute METHOD` in the backend container; return its dict.

    The kwargs go as a Python literal (bench evaluates them), never as JSON. A failure names the
    exit code only: stderr may hold values and is not echoed. OPENFGA_STORE_ID is not passed on.
    """
    argv = [
        *compose,
        "exec",
        "-T",
        "backend",
        "bench",
        "--site",
        site,
        "execute",
        method,
        "--kwargs",
        repr(dict(kwargs)),
    ]
    env = {key: value for key, value in os.environ.items() if key != "OPENFGA_STORE_ID"}
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv,
            capture_output=True,
            text=True,
            check=False,
            cwd=REPO_ROOT,
            env=env,
            timeout=BENCH_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        raise ProjectError(f"bench {method} timed out") from None
    if result.returncode != 0:
        raise ProjectError(f"bench {method} exited {result.returncode}")
    return _parse_return(method, result.stdout)


def _load_id_of(path: Path) -> str:
    if not path.exists():
        raise ProjectError("the projection input is missing: run the input stage first")
    meta = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    return str(meta["load_id"])


def _show(label: str, counts: Mapping[str, object]) -> None:
    print(f"{label}: " + " ".join(f"{key}={value}" for key, value in sorted(counts.items())))


def _dispatch(site: str, stage: str) -> int:
    if stage in ("masters", "transactions", "backfill", "ingest"):
        _load_id_of(INPUT_PATH)  # refuses before any bench call when the input is not there
    if stage in ("input", "all"):
        require_free(WORK_DIR, min_gb=MIN_FREE_GB)
        now = datetime.now(UTC)
        conn = connect_loader()
        try:
            counts = build_input(
                conn,
                sample=SAMPLE_PATH,
                settings=load_settings(),
                load_id=new_load_id(STEP, now),
                out=INPUT_PATH,
            )
            conn.rollback()
        finally:
            conn.close()
        _show("input", counts)
    if stage in ("masters", "all"):
        _show("masters", bench(site, MASTERS_METHOD, {"input_path": CONTAINER_INPUT}))
    if stage in ("transactions", "all"):
        _show(
            "transactions",
            bench(site, RUN_METHOD, {"input_path": CONTAINER_INPUT, "out_dir": CONTAINER_OUT}),
        )
    if stage in ("backfill", "all"):
        _show(
            "backfill",
            bench(site, BACKFILL_METHOD, {"input_path": CONTAINER_INPUT, "out_dir": CONTAINER_OUT}),
        )
    if stage in ("ingest", "all"):
        load_id = _load_id_of(INPUT_PATH)
        now = datetime.now(UTC)
        conn = connect_loader()
        try:
            tables = ingest_mapping(
                conn,
                mapping=ERP_OUT / load_id / MAPPING_NAME,
                load_id=load_id,
                loaded_at=now,
            )
        finally:
            conn.close()
        print(format_counts(tables))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ct_loader.project", description=__doc__.splitlines()[0])
    parser.add_argument("--site", default=DEFAULT_SITE)
    parser.add_argument("--stage", required=True, choices=STAGES)
    args = parser.parse_args(argv)
    try:
        return _dispatch(args.site, args.stage)
    except ProjectError as error:
        print(f"project: {error}")
        return error.exit_code
    except DiskError as error:
        print(f"project: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
