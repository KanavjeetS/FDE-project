"""Supplier contacts and synthetic mail threads (Phase 3, task 3.9, generator B8; spec §2.4 row B8).

Every supplier gets a contact address on the reserved .example domain (RFC 2606). For 300 sampled
BPI suppliers with at least one purchase order, a few threads of a few messages are generated around
the supplier's orders. Message ids are seeded, and every message is one ont.email row.

Id deviation (ADR needed): ont.email.id must match ^eml\\.[a-z0-9]+\\.[a-f0-9]{32}$ (0006), so the
natural part of the key and _src_record_id use the first 32 hex characters of the digest. The
message id keeps the 16-character form of spec §2.4 (<h16@ct.example>), taken from the same digest.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final

import psycopg

from ct_dataplane.bridge.keys import make_key
from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    bottom_k,
    draw,
    insert_or_update,
    pick,
    stream,
)
from ct_loader.upsert import ORG_ID, hash_row

NAME: Final[str] = "email"
VERSION: Final[str] = "1"
SAMPLE_SUPPLIERS: Final[int] = 300
SUBJECTS: Final[tuple[str, ...]] = (
    "PO {doc}: order confirmation",
    "PO {doc}: delivery date",
    "PO {doc}: invoice query",
    "PO {doc}: price update",
)
SUPPLIER_SQL: Final[str] = "SELECT * FROM ont.supplier ORDER BY id"
PO_SQL: Final[str] = (
    "SELECT id, supplier_id, document_no, order_date FROM ont.purchase_order "
    "WHERE _src_system = 'bpi' AND order_date IS NOT NULL ORDER BY id"
)
_SLUG: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class PoRef:
    id: str
    document_no: str
    order_date: date
    supplier_id: str


@dataclass(frozen=True)
class Message:
    key: str
    record_id: str
    message_id: str
    subject: str
    sent_at: datetime
    direction: str
    status: str
    supplier_id: str
    po_id: str
    thread: int
    index: int


def slugify(vendor_code: str) -> str:
    """Lowercase letters and digits, every other run as one hyphen."""
    slug = _SLUG.sub("-", vendor_code.lower()).strip("-")
    if not slug:
        raise SynthError("a vendor code needs at least one letter or digit")
    return slug


def contact_email(vendor_code: str) -> str:
    """ap.<slug>@<slug>.example, on the reserved .example domain."""
    slug = slugify(vendor_code)
    return f"ap.{slug}@{slug}.example"


def build_messages(
    seed: str,
    pos_by_supplier: Mapping[str, Sequence[PoRef]],
    *,
    limit: int = SAMPLE_SUPPLIERS,
) -> list[Message]:
    """Every synthetic message of the sampled suppliers, sorted by key (spec §2.4 B8)."""
    threaded = [supplier for supplier, pos in pos_by_supplier.items() if pos]
    messages: list[Message] = []
    for supplier in bottom_k(seed, NAME, VERSION, threaded, limit):
        orders = sorted(pos_by_supplier[supplier], key=lambda po: po.id)
        threads = 1 + int(draw(seed, NAME, VERSION, supplier, 0) * 3)
        for thread in range(threads):
            thread_key = f"{supplier}|{thread}"
            count = 1 + int(draw(seed, NAME, VERSION, thread_key, 0) * 3)
            order = pick(seed, NAME, VERSION, thread_key, orders, slot=1)
            subject = pick(seed, NAME, VERSION, thread_key, SUBJECTS, slot=2).format(
                doc=order.document_no
            )
            start_days = int(draw(seed, NAME, VERSION, thread_key, 3) * 20)
            step_days = 1 + int(draw(seed, NAME, VERSION, thread_key, 4) * 3)
            day = order.order_date
            base = datetime(day.year, day.month, day.day, 9, tzinfo=UTC)
            for index in range(count):
                digest = hashlib.sha256(
                    f"{seed}|{NAME}|{VERSION}|{supplier}|{thread}|{index}".encode()
                ).hexdigest()
                outbound = index % 2 == 0
                messages.append(
                    Message(
                        key=make_key("eml", "syn", digest[:32]),
                        record_id=digest[:32],
                        message_id=f"<{digest[:16]}@ct.example>",
                        subject=subject if index == 0 else f"Re: {subject}",
                        sent_at=base + timedelta(days=start_days + index * step_days),
                        direction="OUTBOUND" if outbound else "INBOUND",
                        status="SENT" if outbound else "RECEIVED",
                        supplier_id=supplier,
                        po_id=order.id,
                        thread=thread,
                        index=index,
                    )
                )
    return sorted(messages, key=lambda message: message.key)


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write contact addresses on every supplier and the synthetic mail rows (one transaction)."""
    with conn.transaction(), conn.cursor() as cur:
        suppliers = list(stream(lambda: conn.cursor(name=f"{NAME}_sup"), SUPPLIER_SQL, {}))
        pos_by_supplier: dict[str, list[PoRef]] = {}
        for po in stream(lambda: conn.cursor(name=f"{NAME}_po"), PO_SQL, {}):
            supplier = str(po["supplier_id"])
            ordered_on = po["order_date"]
            if not isinstance(ordered_on, date):
                raise SynthError("a purchase order without an order date reached the email step")
            pos_by_supplier.setdefault(supplier, []).append(
                PoRef(
                    id=str(po["id"]),
                    document_no=str(po["document_no"]),
                    order_date=ordered_on,
                    supplier_id=supplier,
                )
            )

        contact_rows: list[tuple[str, dict[str, object]]] = []
        for row in suppliers:
            address = contact_email(str(row["vendor_code"]))
            contact_rows.append(
                (
                    str(row["id"]),
                    {
                        "contact_email": address,
                        "_ont_hash": hash_row("Supplier", {**row, "contact_email": address}),
                    },
                )
            )
        contact_counts = apply_updates(
            cur,
            table="ont.supplier",
            columns=("contact_email",),
            rows=contact_rows,
            load_id=load_id,
            loaded_at=loaded_at,
        )

        messages = build_messages(seed, pos_by_supplier)
        mail_rows: list[dict[str, object]] = []
        for message in messages:
            mail: dict[str, object] = {
                "id": message.key,
                "_src_system": "synthetic",
                "_src_record_id": message.record_id,
                "org_id": ORG_ID,
                "message_id": message.message_id,
                "subject": message.subject,
                "sent_at": message.sent_at,
                "direction": message.direction,
                "status": message.status,
                "supplier_id": message.supplier_id,
            }
            mail["_ont_hash"] = hash_row("Email", mail)
            mail_rows.append(mail)
        mail_counts: TableCounts = insert_or_update(
            cur,
            table="ont.email",
            rows=mail_rows,
            load_id=load_id,
            loaded_at=loaded_at,
            link_columns=("supplier_id",),
        )

    output = OutputHash()
    for supplier, values in contact_rows:
        output.add(supplier, {"contact_email": values["contact_email"]})
    for row in mail_rows:
        output.add(
            str(row["id"]),
            {key: row[key] for key in ("message_id", "subject", "sent_at", "direction", "status")},
        )
    params: dict[str, object] = {
        "threaded_suppliers": len({message.supplier_id for message in messages}),
        "messages": len(messages),
    }
    output.add("_params", params)
    return GenResult(
        name=NAME,
        version=VERSION,
        counts={"ont.supplier": contact_counts, "ont.email": mail_counts},
        rows_out=len(contact_rows) + len(mail_rows),
        output_sha256=output.hexdigest(),
        params=params,
    )
