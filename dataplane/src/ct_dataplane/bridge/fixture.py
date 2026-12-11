"""The seeded ontology fixture (Phase 2, task 2.11; DESIGN section 4; plan:199-215).

`generate()` builds the 10,301 object rows and the 5,000 crosswalk rows of the Phase 2 fixture from
one random.Random(SEED), drawn in a fixed order: types in TABLE_ORDER, keys ascending. Nothing reads
the wall clock, uuid4, hash() or a set. `load()` writes the rows into schema ont as the owner login,
in one transaction, and reports inserted, updated and deleted rows; a second load changes nothing.

CLI: `uv run python -m ct_dataplane.bridge.fixture hash` prints the fixture hash;
`uv run python -m ct_dataplane.bridge.fixture load` loads the fixture into the core database.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import string
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final

import psycopg

from ct_dataplane.bridge.keys import make_key, split_key
from ct_dataplane.bridge.ont_hash import ont_hash
from ct_dataplane.bridge.provenance import (
    MIGRATION,
    camel_case,
    parse_catalog,
    parse_tables,
    pascal_case,
)
from ct_dataplane.db import connect, settings

SEED: Final[int] = 20261209
LOAD_ID: Final[str] = "fixture-20261209"
LOADED_AT: Final[datetime] = datetime(2026, 12, 9, tzinfo=UTC)
SOURCE: Final[str] = "fixture"
ORG_ID: Final[str] = make_key("org", "ct", SOURCE)  # org.ct.fixture
DAY_ONE: Final[date] = date(2018, 1, 1)
ERP_SYSTEM: Final[str] = "erpnext"
ALNUM: Final[str] = string.ascii_uppercase + string.digits

# Rows per table. Event and action tables are empty until actions and Phase 3 write them.
COUNTS: Final[Mapping[str, int]] = {
    "organization": 1,
    "legal_entity": 150,
    "supplier": 150,
    "employee": 100,
    "material": 100,
    "purchase_order": 1000,
    "po_item": 3300,
    "purchase_requisition": 300,
    "goods_receipt": 2000,
    "invoice": 2000,
    "payment": 1200,
    "email": 0,
    "process_event": 0,
    "event_object": 0,
    "exception": 0,
    "action": 0,
    "audit_record": 0,
    "external_id": 5000,
}

TABLE_ORDER: Final[tuple[str, ...]] = tuple(COUNTS)  # parents before children (§3 order)
OBJECT_TABLES: Final[tuple[str, ...]] = tuple(
    t for t in TABLE_ORDER if t not in ("event_object", "external_id")
)
_SQL: Final[str] = MIGRATION.read_text(encoding="utf-8")
COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    table: tuple(column.name for column in columns) for table, columns in parse_tables(_SQL).items()
}
PRIMARY_KEY: Final[Mapping[str, tuple[str, ...]]] = {
    **{table: ("id",) for table in OBJECT_TABLES},
    "event_object": ("event_id", "object_key", "qualifier"),
    "external_id": ("system", "external_type", "external_name"),
}
_LINK_ROWS: Final = [row for row in parse_catalog(_SQL) if row.datatype.startswith("link:")]
# Link columns (catalog datatype link:<L>): foreign keys, not ODL properties, so not hashed.
FK_LINK_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    table: tuple(row.name for row in _LINK_ROWS if row.object_type == table)
    for table in TABLE_ORDER
}
BOOKKEEPING: Final[frozenset[str]] = frozenset({"_load_id", "_loaded_at", "_ont_hash"})


def _key(prefix: str, number: int) -> str:
    """A fixture key, <prefix>.fixture.<six digits>, built by the one key helper (keys.py)."""
    return make_key(prefix, SOURCE, f"{number:06d}")


CT_USERS_FILE: Final[Path] = (
    Path(__file__).resolve().parents[4] / "infra" / "keycloak" / "ct-test-users.json"
)


def keycloak_user_id(username: str) -> str:
    """The fixed Keycloak id of a test user, read from infra/keycloak/ct-test-users.json.

    That file is the one source of truth for the ids (spec_2_13 section 2.2, O5). The fixture
    uses it for requested_by_id, so a segregation-of-duties check can name a real subject.
    """
    data = json.loads(CT_USERS_FILE.read_text(encoding="utf-8"))
    for user in data["users"]:
        if user["username"] == username:
            return str(user["id"])
    raise ValueError(f"no test user {username!r} in {CT_USERS_FILE.name}")


GATE_KEYS: Final[Mapping[str, str]] = {
    "material": _key("mat", 1),
    "pr_approved": _key("pr", 1),
    "pr_rejected": _key("pr", 241),
    "invoice_holdable": _key("inv", 1),
    "invoice_paid": _key("inv", 2),
    "invoice_held": _key("inv", 3),
    "invoice_held_over_10k": _key("inv", 4),
    "invoice_over_10k": _key("inv", 5),
    "invoice_return": _key("inv", 6),
    "invoice_draft": _key("inv", 7),
    "supplier_open": _key("sup", 1),
    "supplier_blocked": _key("sup", 2),
    "supplier_no_email": _key("sup", 3),
    "po_draft": _key("po", 1),
    "po_pending_over_10k": _key("po", 2),
    "po_approved": _key("po", 3),
    "employee_gated": _key("emp", 1),
    "org": ORG_ID,
}

FLOW_TYPES: Final[tuple[str, ...]] = (
    "THREE_WAY_INV_AFTER_GR",
    "THREE_WAY_INV_BEFORE_GR",
    "TWO_WAY",
    "CONSIGNMENT",
)
FLOW_WEIGHTS: Final[tuple[int, ...]] = (70, 15, 10, 5)
SPEND_AREAS: Final[tuple[str, ...]] = (
    "Indirect Materials",
    "Direct Materials",
    "IT Services",
    "Facilities",
    "Logistics",
    "Marketing",
    "Professional Services",
    "Energy",
    "Travel",
    "Maintenance",
)
ITEM_TYPES: Final[tuple[str, ...]] = (
    "Office Supplies",
    "Raw Material",
    "Software",
    "Licence",
    "Cleaning",
    "Freight",
    "Consulting",
    "Utilities",
    "Airfare",
    "Spare Parts",
)
HOLD_COMMENTS: Final[tuple[str, ...]] = (
    "Fixture hold: quantity check",
    "Fixture hold: price check",
    "Fixture hold: missing receipt",
)


@dataclass(frozen=True)
class Fixture:
    """The rows per table, as tuples in the column order of the migration, sorted by key."""

    rows: Mapping[str, tuple[tuple[object, ...], ...]]


@dataclass(frozen=True)
class LoadReport:
    inserted: int
    updated: int
    deleted: int


def _money(value: float | int) -> Decimal:
    return Decimal(f"{value:.2f}")


def _at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


def _lei_check(body: str) -> str:
    """ISO 7064 mod 97-10 check digits of an 18-character LEI body."""
    digits = "".join(str(int(char, 36)) for char in body) + "00"
    return f"{98 - int(digits) % 97:02d}"


def _base(prefix: str, number: int) -> dict[str, object]:
    return {
        "id": _key(prefix, number),
        "_src_system": SOURCE,
        "_src_record_id": f"{number:06d}",
        "_load_id": LOAD_ID,
        "_loaded_at": LOADED_AT,
        "org_id": ORG_ID,
    }


def _erp_invoice_number(number: int) -> int:
    """A permutation of 1..2000 that maps invoice 1 to 42 (the gate invoice's ERPNext name)."""
    return ((number - 1) * 7 + 41) % 2000 + 1


def generate(seed: int = SEED) -> Fixture:
    rng = random.Random(seed)  # noqa: S311 - seeded on purpose: the fixture must be reproducible
    rows: dict[str, list[dict[str, object]]] = {table: [] for table in TABLE_ORDER}

    rows["organization"].append(
        {
            "id": ORG_ID,
            "_src_system": SOURCE,
            "_src_record_id": "000001",
            "_load_id": LOAD_ID,
            "_loaded_at": LOADED_AT,
            "name": "Fixture Org",
        }
    )

    parents = set(rng.sample(range(2, 151), 30))
    for n in range(1, 151):
        body = "FIXT00" + "".join(rng.choice(ALNUM) for _ in range(12))
        status = "ISSUED" if rng.random() < 0.9 else rng.choice(["LAPSED", "RETIRED"])
        parent = _key("le", rng.randint(1, n - 1)) if n in parents else None
        rows["legal_entity"].append(
            {
                **_base("le", n),
                "lei": body + _lei_check(body),
                "legal_name": f"Fixture Entity {n:04d}",
                "status": status,
                "jurisdiction": rng.choice(["DE", "FR", "GB", "NL"]),
                "reporting_exceptions": None,
                "parent_id": parent,
            }
        )

    for n in range(1, 151):
        draw = rng.random()
        blocked = n == 2 or (n not in (1, 3) and draw < 0.05)
        rows["supplier"].append(
            {
                **_base("sup", n),
                "vendor_code": f"V-FX-{n:04d}",
                "name": f"Fixture Supplier {n:04d}",
                "blocked_for_invoices": blocked,
                "contact_email": None if n == 3 else f"ap-sup{n:04d}@supplier.example",
                "risk_score": _money(rng.uniform(0, 100)),
                "legal_entity_id": _key("le", n),
                "rating": rng.choice(["A", "B", "C"]),
                "payment_terms": rng.choice(["Net 30", "Net 45", "Net 60"]),
            }
        )

    for n in range(1, 101):
        system = n >= 97
        rows["employee"].append(
            {
                **_base("emp", n),
                "user_code": f"batch_{n - 97:02d}" if system else f"user_{n:04d}",
                "is_system_actor": system,
                "approval_limit_eur": _money(rng.choice([5000, 10000, 50000])),
            }
        )

    for n in range(1, 101):
        rows["material"].append(
            {
                **_base("mat", n),
                "spend_area_text": SPEND_AREAS[(n - 1) // 10],
                "item_type": ITEM_TYPES[(n - 1) % 10],
            }
        )

    statuses = (
        ["DRAFT"] * 50
        + ["PENDING_APPROVAL"] * 100
        + ["APPROVED"] * 700
        + ["CLOSED"] * 130
        + ["CANCELLED"] * 20
    )
    rng.shuffle(statuses)
    statuses[0:3] = ["DRAFT", "PENDING_APPROVAL", "APPROVED"]
    order_date: dict[int, date] = {}
    po_supplier: dict[int, int] = {}
    approver_id = keycloak_user_id("ct-approver")  # po 2 is the segregation-of-duties case
    for n in range(1, 1001):
        status = statuses[n - 1]
        supplier = 1 if n <= 3 else rng.randint(1, 150)
        approver = _key("emp", rng.randint(1, 100)) if status in ("APPROVED", "CLOSED") else None
        order_date[n] = DAY_ONE + timedelta(days=rng.randint(1, 270))
        po_supplier[n] = supplier
        rows["purchase_order"].append(
            {
                **_base("po", n),
                "document_no": f"PO-{n:06d}",
                "company": "1000",
                "doc_type": "EC",
                "status": status,
                "grand_total_eur": Decimal("0.00"),
                "requested_by_id": approver_id if n == 2 else None,
                "erp_name": f"PUR-ORD-2018-{10000 + n}",
                "supplier_id": _key("sup", supplier),
                "created_by_id": _key("emp", rng.randint(1, 100)),
                "approved_by_id": approver,
                "order_date": order_date[n],
            }
        )

    item_po = list(range(1, 1001)) + [rng.randint(3, 1000) for _ in range(2300)]
    nets: dict[int, Decimal] = {}
    flows: dict[int, str] = {}
    totals: dict[int, Decimal] = {n: Decimal("0.00") for n in range(1, 1001)}
    for n in range(1, 3301):
        flow = rng.choices(FLOW_TYPES, weights=FLOW_WEIGHTS)[0]
        material = 1 if n == 1 else rng.randint(1, 100)
        lognormal = rng.lognormvariate(math.log(1500), 0.8)
        if n == 1:
            net = _money(2400)
        elif n == 2:
            net = _money(12000)
        else:
            net = _money(lognormal)
        quantity = 1 if n <= 2 else rng.randint(1, 50)
        unit = (net.copy_abs() / quantity).quantize(Decimal("0.01"))
        promised = DAY_ONE + timedelta(days=rng.randint(1, 300))
        nets[n] = net
        flows[n] = flow
        totals[item_po[n - 1]] += net
        rows["po_item"].append(
            {
                **_base("poi", n),
                "flow_type": flow,
                "spend_area": SPEND_AREAS[(material - 1) // 10],
                "net_value_eur": net,
                "quantity": quantity,
                "unit_price_eur": unit,
                "promised_date": promised,
                "purchase_order_id": _key("po", item_po[n - 1]),
                "material_id": _key("mat", material),
            }
        )
    for row in rows["purchase_order"]:
        number = int(split_key(str(row["id"]))[2])
        row["grand_total_eur"] = totals[number]

    chosen = sorted(rng.sample(range(1, 3301), 240))
    for n in range(1, 301):
        priority = rng.choice(["Standard", "Expedited", "Emergency"])
        department = rng.choice(["Finance", "Procurement", "Operations", "IT", "Facilities"])
        if n <= 240:
            item = chosen[n - 1]
            po = item_po[item - 1]
            created = max(DAY_ONE, order_date[po] - timedelta(days=rng.randint(0, 10)))
            status = rng.choice(["APPROVED", "APPROVED", "CREATED"])
            total: Decimal | None = nets[item]
            item_key: str | None = _key("poi", item)
            po_key: str | None = _key("po", po)
        else:
            created = DAY_ONE + timedelta(days=rng.randint(1, 270))
            status = "REJECTED" if n <= 270 else "CREATED"
            total = _money(rng.uniform(50, 5000)) if n <= 270 else None
            item_key = None
            po_key = None
        rows["purchase_requisition"].append(
            {
                **_base("pr", n),
                "created_at": _at(created, 8),
                "po_item_id": item_key,
                "total_amount_eur": total,
                "priority": priority,
                "department": department,
                "status": status,
                "purchase_order_id": po_key,
            }
        )

    three_way = [n for n in range(1, 3301) if flows[n] != "TWO_WAY" and flows[n] != "CONSIGNMENT"]
    for n in range(1, 2001):
        item = rng.choice(three_way)
        posted = order_date[item_po[item - 1]] + timedelta(days=rng.randint(1, 60))
        rows["goods_receipt"].append(
            {
                **_base("gr", n),
                "posted_at": _at(posted, 10),
                "quantity": rng.randint(1, 50),
                "value_eur": nets[item],
                "erp_name": f"MAT-PRE-2018-{10000 + n}",
                "condition": rng.choice(["Good", "Good", "Good", "Damaged"]),
                "po_item_id": _key("poi", item),
            }
        )

    _add_invoices_and_payments(rng, rows, item_po, po_supplier)

    for table in ("purchase_order", "invoice", "goods_receipt"):
        for row in rows[table]:
            if row["erp_name"] is not None:
                rows["external_id"].append(
                    {
                        "object_key": row["id"],
                        "object_type": table,
                        "system": ERP_SYSTEM,
                        "external_type": {
                            "purchase_order": "Purchase Order",
                            "invoice": "Purchase Invoice",
                            "goods_receipt": "Purchase Receipt",
                        }[table],
                        "external_name": row["erp_name"],
                        "_load_id": LOAD_ID,
                        "_loaded_at": LOADED_AT,
                    }
                )

    return _finalize(rows)


def _add_invoices_and_payments(
    rng: random.Random,
    rows: dict[str, list[dict[str, object]]],
    item_po: Sequence[int],
    po_supplier: Mapping[int, int],
) -> None:
    remaining = ["PAID"] * 1199 + ["SUBMITTED"] * 695 + ["DRAFT"] * 59 + ["CANCELLED"] * 40
    rng.shuffle(remaining)
    statuses = {n: remaining[n - 8] for n in range(8, 2001)}
    submitted = [n for n in range(8, 2001) if statuses[n] == "SUBMITTED"]
    held = set(rng.sample(submitted, 33))
    returns = set(rng.sample(submitted, 39))
    gate_rows: dict[int, dict[str, object]] = {
        1: {"status": "SUBMITTED", "amount": "1250.00", "held": None},
        2: {"status": "PAID", "amount": "1000.00", "held": None},
        3: {"status": "SUBMITTED", "amount": "980.00", "held": "Fixture hold: price check"},
        4: {"status": "SUBMITTED", "amount": "12500.00", "held": "Fixture hold: over 10k review"},
        5: {"status": "SUBMITTED", "amount": "15000.00", "held": None},
        6: {"status": "SUBMITTED", "amount": "-300.00", "held": None, "return": True},
        7: {"status": "DRAFT", "amount": "500.00", "held": None},
    }
    for n in range(1, 2001):
        if n in gate_rows:
            gate = gate_rows[n]
            status = str(gate["status"])
            amount = Decimal(str(gate["amount"]))
            item, supplier = 1, po_supplier[1]
            is_return = bool(gate.get("return", False))
            hold_comment = gate["held"]
            on_hold = hold_comment is not None
            posted = DAY_ONE + timedelta(days=30 + n)
        else:
            status = statuses[n]
            item = rng.randint(1, 3300)
            supplier = po_supplier[item_po[item - 1]]
            is_return = n in returns
            amount = _money(rng.lognormvariate(math.log(1200), 0.9))
            if is_return:
                amount = -amount
            on_hold = n in held
            hold_comment = rng.choice(HOLD_COMMENTS) if on_hold else None
            posted = DAY_ONE + timedelta(days=rng.randint(1, 270))
        outstanding = Decimal("0.00") if status in ("PAID", "CANCELLED") else amount
        if n == 2:
            outstanding = Decimal("0.00")
        rows["invoice"].append(
            {
                **_base("inv", n),
                "erp_name": f"ACC-PINV-2018-{_erp_invoice_number(n):05d}",
                "supplier_invoice_no": f"SI-{n:06d}",
                "amount_eur": amount,
                "outstanding_eur": outstanding,
                "status": status,
                "is_return": is_return,
                "on_hold": on_hold,
                "hold_comment": hold_comment,
                "posted_at": _at(posted, 9),
                "due_date": posted + timedelta(days=30),
                "po_item_id": _key("poi", item),
                "supplier_id": _key("sup", supplier),
            }
        )

    paid = [row for row in rows["invoice"] if row["status"] == "PAID"]
    for k, invoice in enumerate(paid, start=1):
        late = rng.random() < 0.15
        offset = rng.randint(1, 30) if late else rng.randint(-20, 0)
        due = invoice["due_date"]
        if not isinstance(due, date):
            raise TypeError("every invoice has a due_date (addendum)")
        rows["payment"].append(
            {
                **_base("pay", k),
                "cleared_at": _at(due + timedelta(days=offset), 10),
                "amount_eur": invoice["amount_eur"],
                "payment_method": rng.choice(["ACH", "Check", "Bank Transfer"]),
                "invoice_id": invoice["id"],
            }
        )


def _finalize(rows: Mapping[str, list[dict[str, object]]]) -> Fixture:
    """Check every generated row against the migration's columns, hash it, and sort by key."""
    out: dict[str, tuple[tuple[object, ...], ...]] = {}
    for table in TABLE_ORDER:
        records: list[dict[str, object]] = []
        for raw in rows[table]:
            unknown = sorted(set(raw) - set(COLUMNS[table]))
            missing = [c for c in COLUMNS[table] if c not in raw and c != "_ont_hash"]
            if unknown or missing:
                raise ValueError(f"{table}: unknown columns {unknown}, missing columns {missing}")
            record = {column: raw.get(column) for column in COLUMNS[table]}
            if table in OBJECT_TABLES:
                record["_ont_hash"] = ont_hash(pascal_case(table), hashed_props(table, record))
            records.append(record)
        records.sort(key=lambda r: tuple(str(r[c]) for c in PRIMARY_KEY[table]))
        out[table] = tuple(tuple(r[c] for c in COLUMNS[table]) for r in records)
    return Fixture(rows=out)


def hashed_props(table: str, row: Mapping[str, object]) -> dict[str, object]:
    """The ODL property map the bridge sends for one object row (what _ont_hash covers)."""
    skipped = FK_LINK_COLUMNS.get(table, ())
    return {
        camel_case(column): row[column]
        for column in COLUMNS[table]
        if column not in skipped and column not in BOOKKEEPING
    }


def _cell(value: object) -> str:
    return r"\N" if value is None else str(value)


def fixture_hash(fixture: Fixture) -> str:
    """SHA-256 of the sorted, tab-separated lines that identify every row and its links."""
    lines: list[str] = []
    for table in OBJECT_TABLES:
        names = COLUMNS[table]
        id_at, hash_at = names.index("id"), names.index("_ont_hash")
        fk_at = [names.index(column) for column in FK_LINK_COLUMNS.get(table, ())]
        for row in fixture.rows[table]:
            cells = [row[i] for i in fk_at]
            lines.append(
                "\t".join(
                    [
                        "object",
                        table,
                        str(row[id_at]),
                        str(row[hash_at]),
                        *(_cell(c) for c in cells),
                    ]
                )
            )
    for row in fixture.rows["event_object"]:
        lines.append("\t".join(["link", "event_object", *(_cell(c) for c in row[:3])]))
    names = COLUMNS["external_id"]
    system_at, type_at = names.index("system"), names.index("external_type")
    name_at, key_at = names.index("external_name"), names.index("object_key")
    for row in fixture.rows["external_id"]:
        lines.append(
            "\t".join(
                [
                    "xid",
                    str(row[system_at]),
                    str(row[type_at]),
                    str(row[name_at]),
                    str(row[key_at]),
                ]
            )
        )
    return hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()


def load(conn: psycopg.Connection[tuple[object, ...]], fixture: Fixture) -> LoadReport:
    """Upsert every fixture row, then delete fixture rows that left the set. One transaction."""
    inserted = updated = deleted = 0
    with conn.transaction(), conn.cursor() as cur:
        for table in TABLE_ORDER:
            columns = COLUMNS[table]
            stage = f"stage_{table}"
            key = ", ".join(PRIMARY_KEY[table])
            cur.execute(f"CREATE TEMP TABLE {stage} (LIKE ont.{table}) ON COMMIT DROP")
            with cur.copy(f"COPY {stage} ({', '.join(columns)}) FROM STDIN") as copy:
                for row in fixture.rows[table]:
                    copy.write_row(row)
            assign = ", ".join(f"{column} = EXCLUDED.{column}" for column in columns)
            cur.execute(
                f"INSERT INTO ont.{table} AS o SELECT * FROM {stage} "  # noqa: S608
                f"ON CONFLICT ({key}) DO UPDATE SET {assign} "
                "WHERE ROW(o.*) IS DISTINCT FROM ROW(EXCLUDED.*) RETURNING (xmax = 0)"
            )
            for (was_inserted,) in cur.fetchall():
                inserted += 1 if was_inserted else 0
                updated += 0 if was_inserted else 1
        for table in reversed(TABLE_ORDER):
            key = ", ".join(PRIMARY_KEY[table])
            if table == "external_id":
                scope = "_load_id LIKE 'fixture-%'"
            else:
                scope = "_src_system = 'fixture'"
            cur.execute(
                f"DELETE FROM ont.{table} WHERE {scope} "  # noqa: S608
                f"AND ({key}) NOT IN (SELECT {key} FROM stage_{table})"
            )
            deleted += cur.rowcount
    return LoadReport(inserted=inserted, updated=updated, deleted=deleted)


def main(argv: Sequence[str]) -> int:
    if list(argv) == ["hash"]:
        sys.stdout.write(fixture_hash(generate()) + "\n")
        return 0
    if list(argv) == ["load"]:
        started = time.monotonic()
        with connect(settings()) as conn:
            report = load(conn, generate())
        elapsed = time.monotonic() - started
        sys.stdout.write(
            f"fixture load: inserted={report.inserted} updated={report.updated} "
            f"deleted={report.deleted} seconds={elapsed:.1f}\n"
        )
        return 0
    sys.stderr.write("usage: python -m ct_dataplane.bridge.fixture hash|load\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
