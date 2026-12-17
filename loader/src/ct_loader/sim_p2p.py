"""The simulated P2P log: stg tables, then the ontology (Phase 3, task 3.5).

ONTOLOGY_REQUIREMENTS §5-6 give the expected figures. Source: data/raw/ocel_sim/02_p2p.xml
(landed as ocel_sim, verified by land.verify). Key source 'sim'.
Stages: parse (iterparse) -> stg.sim_object / stg.sim_event / stg.sim_e2o (merge, hash-compared) ->
dq_bpi flags on sim_event -> build (set-based SQL over stg, Python only hashes) -> answers.

Nothing is deleted. Rerunning changes nothing: every merge compares a row hash (or the ordinal) and
every event_object or exception insert is ON CONFLICT DO NOTHING.

The three-way match tolerance is HOLD_TOLERANCE_EUR (owner decision: the document's ±1). An order
is HOLD when |sum of its invoices - its grand total| > the tolerance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

import psycopg
from psycopg.types.json import Jsonb

from ct_dataplane.db import REPO_ROOT
from ct_loader import dq_bpi
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts, format_counts, is_noop
from ct_loader.runlog import finish as finish_run
from ct_loader.runlog import start as start_run
from ct_loader.upsert import ORG_ID, copy_rows, ensure_org, hash_row, merge, stale, temp_like

Conn = psycopg.Connection[tuple[object, ...]]

SOURCE: Final[str] = "ocel_sim"
RELATIVE_PATH: Final[str] = "ocel_sim/02_p2p.xml"
KEY_SOURCE: Final[str] = "sim"
HOLD_TOLERANCE_EUR: Final[Decimal] = Decimal("1")  # owner decision: the document's ±1 (kept named)
load_day = dq_bpi.load_day

ORDER_TYPE: Final[str] = "Purchase Order"
MISMATCH_ACTIVITY: Final[str] = "Three-way Match - Mismatch Found"
_EVENT_ID: Final[re.Pattern[str]] = re.compile(r"E[0-9]+")


class SimError(RuntimeError):
    """The file or the staged data breaks an assumption of this loader. Nothing is written."""


@dataclass(frozen=True)
class SimObject:
    object_id: str
    object_type: str
    attrs: Mapping[str, str]


@dataclass(frozen=True)
class SimEvent:
    event_id: str
    event_no: int
    event_type: str
    ts_raw: str
    occurred_at: datetime
    user_code: str | None
    cost_center: str | None
    location: str | None
    attrs: Mapping[str, str]


@dataclass(frozen=True)
class SimE2O:
    event_id: str
    object_id: str
    qualifier: str
    ordinal: int


@dataclass(frozen=True)
class SimLog:
    objects: tuple[SimObject, ...]
    events: tuple[SimEvent, ...]
    e2o: tuple[SimE2O, ...]


@dataclass(frozen=True)
class ExerciseAnswers:
    orders: int
    ok: int
    hold: int
    po3411_ok: bool
    po3411_supplier: str
    mismatch_events: int
    mismatch_orders: int
    mismatch_and_held: int
    held_two_invoices: int
    reused_invoice_numbers: int
    held_touching_reused: int
    held_with_neither: int
    held_paid: int
    payment_links: int
    late_payments: int
    min_days_early: int
    max_days_early: int
    rating: dict[str, tuple[int, int]]  # rating -> (held send events, send events)
    dq1_rows: int
    dq1_invoice_numbers: int


# ─── parse ───────────────────────────────────────────────────────────────────────────────────────


def _attributes(elem: ET.Element) -> dict[str, str]:
    values: dict[str, str] = {}
    for attribute in elem.findall("attributes/attribute"):
        name = attribute.get("name")
        if not name:
            raise SimError("an attribute without a name")
        values[name] = attribute.text or ""
    return values


def _read_object(elem: ET.Element) -> SimObject:
    object_id = elem.get("id")
    object_type = elem.get("type")
    if not object_id or not object_type:
        raise SimError("an object without id or type")
    return SimObject(object_id=object_id, object_type=object_type, attrs=_attributes(elem))


def _read_event(elem: ET.Element) -> tuple[SimEvent, list[SimE2O]]:
    event_id = elem.get("id")
    event_type = elem.get("type")
    time_text = elem.get("time")
    if not event_id or not event_type or not time_text:
        raise SimError("an event without id, type or time")
    if not _EVENT_ID.fullmatch(event_id):
        raise SimError(f"an event id must be E<number>: {event_id!r}")
    occurred = datetime.fromisoformat(time_text)
    occurred = (
        occurred.astimezone(UTC) if occurred.tzinfo is not None else occurred.replace(tzinfo=UTC)
    )
    attrs = _attributes(elem)
    event = SimEvent(
        event_id=event_id,
        event_no=int(event_id[1:]),
        event_type=event_type,
        ts_raw=time_text,
        occurred_at=occurred,
        user_code=attrs.get("user") or None,
        cost_center=attrs.get("cost_center") or None,
        location=attrs.get("location") or None,
        attrs=attrs,
    )
    links: list[SimE2O] = []
    for ordinal, relation in enumerate(elem.findall("objects/relationship"), start=1):
        target = relation.get("object-id")
        if not target:
            raise SimError(f"event {event_id} names an object without an id")
        links.append(
            SimE2O(
                event_id=event_id,
                object_id=target,
                qualifier=relation.get("qualifier", "None"),
                ordinal=ordinal,
            )
        )
    return event, links


def parse(path: Path) -> SimLog:
    """Read the whole file. Top-level objects and events are cleared as they are read."""
    objects: list[SimObject] = []
    events: list[SimEvent] = []
    links: list[SimE2O] = []
    for _, elem in ET.iterparse(path, events=("end",)):  # noqa: S314 (trusted local file)
        if elem.tag == "object":
            objects.append(_read_object(elem))
            elem.clear()
        elif elem.tag == "event":
            event, event_links = _read_event(elem)
            events.append(event)
            links.extend(event_links)
            elem.clear()
    object_ids = [obj.object_id for obj in objects]
    if len(set(object_ids)) != len(object_ids):
        raise SimError("an object id appears twice in the file")
    event_ids = [event.event_id for event in events]
    if len(set(event_ids)) != len(event_ids):
        raise SimError("an event id appears twice in the file")
    known = set(object_ids)
    missing = sorted({link.object_id for link in links} - known)
    if missing:
        raise SimError(f"an event names an object that is not in the file: {missing[0]}")
    return SimLog(objects=tuple(objects), events=tuple(events), e2o=tuple(links))


def is_hold(invoiced: Decimal, ordered: Decimal) -> bool:
    """The three-way match rule: HOLD when the invoiced sum differs from the order by more than the
    tolerance. Same rule as HOLD_TOLERANCE_EUR in SQL (answers)."""
    return abs(invoiced - ordered) > HOLD_TOLERANCE_EUR


def row_hash(values: Mapping[str, object]) -> str:
    """SHA-256 of the source values, canonical JSON (sorted keys, no ASCII escaping)."""
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ─── stage ───────────────────────────────────────────────────────────────────────────────────────

OBJECT_COLUMNS: Final[tuple[str, ...]] = (
    "object_id",
    "object_type",
    "attrs",
    "_load_id",
    "_loaded_at",
    "_row_hash",
)
EVENT_COLUMNS: Final[tuple[str, ...]] = (
    "event_id",
    "event_no",
    "event_type",
    "ts_raw",
    "occurred_at",
    "user_code",
    "cost_center",
    "location",
    "attrs",
    "_load_id",
    "_loaded_at",
    "_row_hash",
)
E2O_COLUMNS: Final[tuple[str, ...]] = (
    "event_id",
    "object_id",
    "qualifier",
    "ordinal",
    "_load_id",
    "_loaded_at",
)


def _drop_temp(cur: psycopg.Cursor[tuple[object, ...]], table: str) -> None:
    """Drop the temp copy of `table` if an earlier call in this transaction left one."""
    temp = "tmp_" + table.replace(".", "_")
    cur.execute(f"DROP TABLE IF EXISTS pg_temp.{temp}")


def _fresh_temp(cur: psycopg.Cursor[tuple[object, ...]], table: str) -> str:
    """A temp copy of `table`, after dropping one left by an earlier call in this transaction."""
    _drop_temp(cur, table)
    return temp_like(cur, table)


def _merged(
    cur: psycopg.Cursor[tuple[object, ...]],
    *,
    target: str,
    temp: str,
    columns: Sequence[str],
    key: Sequence[str],
    compare: Sequence[str],
    scope: str,
    keep_on_update: Sequence[str] = (),
) -> TableCounts:
    counts = merge(
        cur,
        target=target,
        temp=temp,
        columns=columns,
        key=key,
        compare=compare,
        keep_on_update=keep_on_update,
    )
    missing = stale(cur, target=target, temp=temp, key=key, scope_sql=scope)
    return TableCounts(
        inserted=counts.inserted,
        updated=counts.updated,
        unchanged=counts.unchanged,
        stale=missing,
    )


def stage(conn: Conn, log: SimLog, *, load_id: str, loaded_at: datetime) -> dict[str, TableCounts]:
    """Merge the parsed rows into stg.sim_object, stg.sim_event and stg.sim_e2o (one batch).

    Row hashes cover the source values only; ts_quality and tie_group are left to dq_bpi.
    """
    cur = conn.cursor()
    counts: dict[str, TableCounts] = {}

    temp = _fresh_temp(cur, "stg.sim_object")
    copy_rows(
        cur,
        temp,
        OBJECT_COLUMNS,
        (
            (
                obj.object_id,
                obj.object_type,
                Jsonb(dict(obj.attrs)),
                load_id,
                loaded_at,
                row_hash(
                    {"object_id": obj.object_id, "object_type": obj.object_type, "attrs": obj.attrs}
                ),
            )
            for obj in log.objects
        ),
    )
    counts["stg.sim_object"] = _merged(
        cur,
        target="stg.sim_object",
        temp=temp,
        columns=OBJECT_COLUMNS,
        key=("object_id",),
        compare=("_row_hash",),
        scope="TRUE",
    )

    temp = _fresh_temp(cur, "stg.sim_event")
    copy_rows(
        cur,
        temp,
        EVENT_COLUMNS,
        (
            (
                event.event_id,
                event.event_no,
                event.event_type,
                event.ts_raw,
                event.occurred_at,
                event.user_code,
                event.cost_center,
                event.location,
                Jsonb(dict(event.attrs)),
                load_id,
                loaded_at,
                row_hash(
                    {
                        "event_id": event.event_id,
                        "event_no": event.event_no,
                        "event_type": event.event_type,
                        "ts_raw": event.ts_raw,
                        "user_code": event.user_code,
                        "cost_center": event.cost_center,
                        "location": event.location,
                        "attrs": event.attrs,
                    }
                ),
            )
            for event in log.events
        ),
    )
    counts["stg.sim_event"] = _merged(
        cur,
        target="stg.sim_event",
        temp=temp,
        columns=EVENT_COLUMNS,
        key=("event_id",),
        compare=("_row_hash",),
        scope="TRUE",
        keep_on_update=("ts_quality", "tie_group"),
    )

    temp = _fresh_temp(cur, "stg.sim_e2o")
    copy_rows(
        cur,
        temp,
        E2O_COLUMNS,
        (
            (link.event_id, link.object_id, link.qualifier, link.ordinal, load_id, loaded_at)
            for link in log.e2o
        ),
    )
    counts["stg.sim_e2o"] = _merged(
        cur,
        target="stg.sim_e2o",
        temp=temp,
        columns=E2O_COLUMNS,
        key=("event_id", "object_id", "qualifier"),
        compare=("ordinal",),
        scope="TRUE",
    )
    return counts


# ─── build: context temp tables (set-based; one per derived fact) ────────────────────────────────

CTX_TABLES: Final[tuple[str, ...]] = (
    "sim_eo",
    "sim_ev_po",
    "sim_send",
    "sim_rinv",
    "sim_inv",
    "sim_gr",
    "sim_pay",
    "sim_po_created",
    "sim_po_approved",
    "sim_po_supplier",
    "sim_pr_created",
    "sim_pr_po",
    "sim_dq1",
)

CTX_SQL: Final[tuple[str, ...]] = (
    # one row per (event, object): the event facts next to the object
    """CREATE TEMP TABLE sim_eo ON COMMIT DROP AS
    SELECT x.event_id, e.event_no, e.event_type, e.occurred_at, e.user_code, x.object_id,
           x.ordinal, o.object_type
    FROM stg.sim_e2o AS x
    JOIN stg.sim_event AS e ON e.event_id = x.event_id
    JOIN stg.sim_object AS o ON o.object_id = x.object_id""",
    # the order named by an event (one per event; build refuses two)
    """CREATE TEMP TABLE sim_ev_po ON COMMIT DROP AS
    SELECT event_id, min(object_id) AS po_id
    FROM sim_eo WHERE object_type = 'Purchase Order' GROUP BY event_id""",
    # one row per Send PO to Supplier event
    """CREATE TEMP TABLE sim_send ON COMMIT DROP AS
    SELECT p.event_id, p.event_no, p.occurred_at, p.object_id AS po_id,
           min(s.object_id) AS supplier_id
    FROM sim_eo AS p
    JOIN sim_eo AS s ON s.event_id = p.event_id AND s.object_type = 'Supplier'
    WHERE p.object_type = 'Purchase Order' AND p.event_type = 'Send PO to Supplier'
    GROUP BY p.event_id, p.event_no, p.occurred_at, p.object_id""",
    # Receive Invoice events, with the order named in the event
    """CREATE TEMP TABLE sim_rinv ON COMMIT DROP AS
    SELECT i.event_id, i.event_no, i.occurred_at, i.object_id AS invoice_id, p.po_id
    FROM sim_eo AS i
    JOIN sim_ev_po AS p ON p.event_id = i.event_id
    WHERE i.object_type = 'Invoice' AND i.event_type = 'Receive Invoice'""",
    # the invoice rows: (invoice id, order) pairs, earliest receipt
    """CREATE TEMP TABLE sim_inv ON COMMIT DROP AS
    SELECT invoice_id, po_id, min(occurred_at) AS posted_at
    FROM sim_rinv GROUP BY invoice_id, po_id""",
    # the goods receipt rows: (goods receipt id, order) pairs
    """CREATE TEMP TABLE sim_gr ON COMMIT DROP AS
    SELECT DISTINCT g.object_id AS grn_id, p.po_id
    FROM sim_eo AS g
    JOIN sim_ev_po AS p ON p.event_id = g.event_id
    WHERE g.object_type = 'Goods Receipt' AND g.event_type = 'Receive Goods'""",
    # payment rule: the order of the latest Receive Invoice of that invoice id at or before payment
    """CREATE TEMP TABLE sim_pay ON COMMIT DROP AS
    SELECT pe.event_id, pe.event_no, pe.occurred_at, pe.payment_id, pe.invoice_id, r.po_id
    FROM (
        SELECT x.event_id, x.event_no, x.occurred_at,
               min(x.object_id) FILTER (WHERE x.object_type = 'Payment') AS payment_id,
               min(x.object_id) FILTER (WHERE x.object_type = 'Invoice') AS invoice_id
        FROM sim_eo AS x
        WHERE x.event_type = 'Make Payment'
        GROUP BY x.event_id, x.event_no, x.occurred_at
    ) AS pe
    LEFT JOIN LATERAL (
        SELECT ri.po_id
        FROM sim_rinv AS ri
        WHERE ri.invoice_id = pe.invoice_id
          AND (ri.occurred_at, ri.event_no) <= (pe.occurred_at, pe.event_no)
        ORDER BY ri.occurred_at DESC, ri.event_no DESC
        LIMIT 1
    ) AS r ON true""",
    # the earliest Create PO (either variant) and Approve PO of each order
    """CREATE TEMP TABLE sim_po_created ON COMMIT DROP AS
    SELECT DISTINCT ON (object_id) object_id AS po_id, user_code
    FROM sim_eo
    WHERE object_type = 'Purchase Order' AND left(event_type, 9) = 'Create PO'
    ORDER BY object_id, occurred_at, event_no""",
    """CREATE TEMP TABLE sim_po_approved ON COMMIT DROP AS
    SELECT DISTINCT ON (object_id) object_id AS po_id, user_code
    FROM sim_eo
    WHERE object_type = 'Purchase Order' AND event_type = 'Approve PO'
    ORDER BY object_id, occurred_at, event_no""",
    # the supplier of an order: the Supplier of its earliest Send PO to Supplier
    """CREATE TEMP TABLE sim_po_supplier ON COMMIT DROP AS
    SELECT DISTINCT ON (po_id) po_id, supplier_id
    FROM sim_send
    ORDER BY po_id, occurred_at, event_no""",
    # requisitions: earliest Create PR, and the order of the earliest Create PO that lists it
    """CREATE TEMP TABLE sim_pr_created ON COMMIT DROP AS
    SELECT object_id AS pr_id, min(occurred_at) AS created_at
    FROM sim_eo
    WHERE object_type = 'Purchase Requisition' AND event_type = 'Create PR'
    GROUP BY object_id""",
    """CREATE TEMP TABLE sim_pr_po ON COMMIT DROP AS
    SELECT DISTINCT ON (r.object_id) r.object_id AS pr_id, p.po_id
    FROM sim_eo AS r
    JOIN sim_ev_po AS p ON p.event_id = r.event_id
    WHERE r.object_type = 'Purchase Requisition' AND left(r.event_type, 9) = 'Create PO'
    ORDER BY r.object_id, r.occurred_at, r.event_no""",
    # invoice ids that name more than one order (DQ1)
    """CREATE TEMP TABLE sim_dq1 ON COMMIT DROP AS
    SELECT invoice_id FROM sim_inv
    GROUP BY invoice_id HAVING count(DISTINCT po_id) > 1""",
)

CHECK_ONE_ORDER_SQL: Final[str] = (
    "SELECT count(*) FROM (SELECT event_id FROM sim_eo WHERE object_type = 'Purchase Order' "
    "GROUP BY event_id HAVING count(DISTINCT object_id) > 1) AS two"
)


# ─── build: one SELECT per ontology table (columns = the ont table, minus the bookkeeping) ──────

SIM_SQL: Final[dict[str, str]] = {
    "employee": """
    SELECT stg.ct_key('emp', 'sim', u.user_code) AS id, 'sim' AS _src_system,
           u.user_code AS _src_record_id, %(org)s AS org_id, u.user_code AS user_code,
           false AS is_system_actor, NULL::numeric(18,2) AS approval_limit_eur
    FROM (SELECT DISTINCT user_code FROM stg.sim_event WHERE user_code IS NOT NULL) AS u
    ORDER BY id""",
    "supplier": """
    SELECT stg.ct_key('sup', 'sim', o.object_id) AS id, 'sim' AS _src_system,
           o.object_id AS _src_record_id, %(org)s AS org_id, o.object_id AS vendor_code,
           o.attrs->>'supplier_name' AS name, false AS blocked_for_invoices,
           NULL::text AS contact_email, NULL::numeric(18,2) AS risk_score,
           NULL::text AS legal_entity_id, o.attrs->>'supplier_rating' AS rating,
           o.attrs->>'terms' AS payment_terms
    FROM stg.sim_object AS o
    WHERE o.object_type = 'Supplier'
    ORDER BY id""",
    "purchase_order": """
    SELECT stg.ct_key('po', 'sim', o.object_id) AS id, 'sim' AS _src_system,
           o.object_id AS _src_record_id, %(org)s AS org_id, o.object_id AS document_no,
           'sim' AS company, 'sim' AS doc_type,
           CASE WHEN ap.po_id IS NULL THEN 'PENDING_APPROVAL' ELSE 'APPROVED' END AS status,
           round((o.attrs->>'total_amount')::numeric, 2) AS grand_total_eur,
           NULL::text AS requested_by_id, NULL::text AS erp_name,
           stg.ct_key('sup', 'sim', sp.supplier_id) AS supplier_id,
           stg.ct_key('emp', 'sim', cr.user_code) AS created_by_id,
           stg.ct_key('emp', 'sim', ap.user_code) AS approved_by_id,
           (o.attrs->>'order_date')::timestamp::date AS order_date
    FROM stg.sim_object AS o
    LEFT JOIN sim_po_created AS cr ON cr.po_id = o.object_id
    LEFT JOIN sim_po_approved AS ap ON ap.po_id = o.object_id
    LEFT JOIN sim_po_supplier AS sp ON sp.po_id = o.object_id
    WHERE o.object_type = 'Purchase Order'
    ORDER BY id""",
    "po_item": """
    SELECT stg.ct_key('poi', 'sim', o.object_id) AS id, 'sim' AS _src_system,
           o.object_id AS _src_record_id, %(org)s AS org_id,
           'THREE_WAY_INV_AFTER_GR' AS flow_type, NULL::text AS spend_area,
           round((o.attrs->>'total_amount')::numeric, 2) AS net_value_eur,
           NULL::integer AS quantity, NULL::numeric(18,2) AS unit_price_eur,
           NULL::date AS promised_date,
           stg.ct_key('po', 'sim', o.object_id) AS purchase_order_id,
           NULL::text AS material_id
    FROM stg.sim_object AS o
    WHERE o.object_type = 'Purchase Order'
    ORDER BY id""",
    "purchase_requisition": """
    SELECT stg.ct_key('pr', 'sim', o.object_id) AS id, 'sim' AS _src_system,
           o.object_id AS _src_record_id, %(org)s AS org_id, c.created_at AS created_at,
           NULL::text AS po_item_id,
           round((o.attrs->>'total_amount')::numeric, 2) AS total_amount_eur,
           o.attrs->>'priority' AS priority, o.attrs->>'department' AS department,
           CASE WHEN EXISTS (SELECT 1 FROM sim_eo AS r
                             WHERE r.object_id = o.object_id AND r.event_type = 'Reject PR')
                THEN 'REJECTED'
                WHEN EXISTS (SELECT 1 FROM sim_eo AS a
                             WHERE a.object_id = o.object_id AND a.event_type = 'Approve PR')
                THEN 'APPROVED' ELSE 'CREATED' END AS status,
           stg.ct_key('po', 'sim', pp.po_id) AS purchase_order_id
    FROM stg.sim_object AS o
    LEFT JOIN sim_pr_created AS c ON c.pr_id = o.object_id
    LEFT JOIN sim_pr_po AS pp ON pp.pr_id = o.object_id
    WHERE o.object_type = 'Purchase Requisition'
    ORDER BY id""",
    "goods_receipt": """
    SELECT stg.ct_key('gr', 'sim', g.grn_id || '.' || g.po_id) AS id, 'sim' AS _src_system,
           g.grn_id || '.' || g.po_id AS _src_record_id, %(org)s AS org_id,
           (o.attrs->>'receipt_date')::timestamp AT TIME ZONE 'UTC' AS posted_at,
           NULL::integer AS quantity, NULL::numeric(18,2) AS value_eur,
           NULL::text AS erp_name, o.attrs->>'condition' AS "condition",
           stg.ct_key('poi', 'sim', g.po_id) AS po_item_id
    FROM sim_gr AS g
    JOIN stg.sim_object AS o ON o.object_id = g.grn_id
    ORDER BY id""",
    "invoice": """
    SELECT stg.ct_key('inv', 'sim', i.invoice_id || '.' || i.po_id) AS id, 'sim' AS _src_system,
           i.invoice_id || '.' || i.po_id AS _src_record_id, %(org)s AS org_id,
           NULL::text AS erp_name, o.attrs->>'invoice_number' AS supplier_invoice_no,
           round((o.attrs->>'amount')::numeric, 2) AS amount_eur,
           CASE WHEN i.paid THEN 0::numeric(18,2)
                ELSE round((o.attrs->>'amount')::numeric, 2) END AS outstanding_eur,
           CASE WHEN i.paid THEN 'PAID' ELSE 'SUBMITTED' END AS status,
           false AS is_return, false AS on_hold, NULL::text AS hold_comment,
           i.posted_at AS posted_at, (o.attrs->>'due_date')::timestamp::date AS due_date,
           stg.ct_key('poi', 'sim', i.po_id) AS po_item_id,
           stg.ct_key('sup', 'sim', sp.supplier_id) AS supplier_id
    FROM (
        SELECT si.invoice_id, si.po_id, si.posted_at,
               EXISTS (SELECT 1 FROM sim_pay AS p
                       WHERE p.invoice_id = si.invoice_id AND p.po_id = si.po_id) AS paid
        FROM sim_inv AS si
    ) AS i
    JOIN stg.sim_object AS o ON o.object_id = i.invoice_id
    JOIN sim_po_supplier AS sp ON sp.po_id = i.po_id
    ORDER BY id""",
    "payment": """
    SELECT stg.ct_key('pay', 'sim', p.payment_id || '.' || p.invoice_id || '.' || p.po_id) AS id,
           'sim' AS _src_system,
           p.payment_id || '.' || p.invoice_id || '.' || p.po_id AS _src_record_id,
           %(org)s AS org_id,
           (o.attrs->>'payment_date')::timestamp AT TIME ZONE 'UTC' AS cleared_at,
           round((o.attrs->>'amount')::numeric, 2) AS amount_eur,
           o.attrs->>'payment_method' AS payment_method,
           stg.ct_key('inv', 'sim', p.invoice_id || '.' || p.po_id) AS invoice_id
    FROM sim_pay AS p
    JOIN stg.sim_object AS o ON o.object_id = p.payment_id
    ORDER BY id""",
    "process_event": """
    SELECT stg.ct_key('evt', 'sim', e.event_id) AS id, 'sim' AS _src_system,
           e.event_id AS _src_record_id, %(org)s AS org_id, e.event_type AS activity,
           e.occurred_at AS occurred_at, e.occurred_at AS recorded_at, e.ts_quality AS ts_quality,
           e.cost_center AS cost_center, stg.ct_key('emp', 'sim', e.user_code) AS performed_by_id
    FROM stg.sim_event AS e
    ORDER BY id""",
}

LINK_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "organization": (),
    "supplier": ("legal_entity_id",),
    "employee": (),
    "purchase_order": ("supplier_id", "created_by_id", "approved_by_id"),
    "po_item": ("purchase_order_id", "material_id"),
    "purchase_requisition": ("po_item_id", "purchase_order_id"),
    "goods_receipt": ("po_item_id",),
    "invoice": ("po_item_id", "supplier_id"),
    "payment": ("invoice_id",),
    "process_event": ("performed_by_id",),
    "exception": ("invoice_id", "po_item_id", "purchase_order_id", "supplier_id"),
}
TYPE_NAME: Final[dict[str, str]] = {
    "organization": "Organization",
    "supplier": "Supplier",
    "employee": "Employee",
    "purchase_order": "PurchaseOrder",
    "po_item": "PoItem",
    "purchase_requisition": "PurchaseRequisition",
    "goods_receipt": "GoodsReceipt",
    "invoice": "Invoice",
    "payment": "Payment",
    "process_event": "ProcessEvent",
    "exception": "Exception",
}
TABLE_ORDER: Final[tuple[str, ...]] = (
    "organization",
    "supplier",
    "employee",
    "purchase_order",
    "po_item",
    "purchase_requisition",
    "goods_receipt",
    "invoice",
    "payment",
    "process_event",
    "event_object",
    "exception",
)

EVENT_OBJECT_SQL: Final[str] = """
WITH cand AS (
    SELECT DISTINCT event_id, object_key, qualifier
    FROM (
        SELECT x.event_id, stg.ct_key('pr', 'sim', x.object_id) AS object_key,
               'requisition' AS qualifier
        FROM sim_eo AS x WHERE x.object_type = 'Purchase Requisition'
        UNION ALL
        SELECT x.event_id, stg.ct_key('po', 'sim', x.object_id), 'order'
        FROM sim_eo AS x WHERE x.object_type = 'Purchase Order'
        UNION ALL
        SELECT x.event_id, stg.ct_key('poi', 'sim', x.object_id), 'item'
        FROM sim_eo AS x WHERE x.object_type = 'Purchase Order'
        UNION ALL
        SELECT x.event_id, stg.ct_key('sup', 'sim', x.object_id), 'supplier'
        FROM sim_eo AS x WHERE x.object_type = 'Supplier'
        UNION ALL
        SELECT x.event_id, stg.ct_key('gr', 'sim', x.object_id || '.' || ep.po_id), 'goods_receipt'
        FROM sim_eo AS x
        JOIN sim_ev_po AS ep ON ep.event_id = x.event_id
        WHERE x.object_type = 'Goods Receipt'
        UNION ALL
        SELECT x.event_id,
               stg.ct_key('inv', 'sim', x.object_id || '.' || COALESCE(ep.po_id, pay.po_id)),
               'invoice'
        FROM sim_eo AS x
        LEFT JOIN sim_ev_po AS ep ON ep.event_id = x.event_id
        LEFT JOIN sim_pay AS pay ON pay.event_id = x.event_id
        WHERE x.object_type = 'Invoice'
        UNION ALL
        SELECT p.event_id,
               stg.ct_key('pay', 'sim', p.payment_id || '.' || p.invoice_id || '.' || p.po_id),
               'payment'
        FROM sim_pay AS p
    ) AS u
), ins AS (
    INSERT INTO ont.event_object
        (event_id, object_key, qualifier, _src_system, _src_record_id, _load_id, _loaded_at)
    SELECT stg.ct_key('evt', 'sim', event_id), object_key, qualifier, 'sim', event_id,
           %(load_id)s, %(loaded_at)s
    FROM cand
    ON CONFLICT DO NOTHING
    RETURNING 1
)
SELECT (SELECT count(*) FROM cand), (SELECT count(*) FROM ins)
"""

EXCEPTION_SQL: Final[str] = """
SELECT stg.ct_key('exc', 'dq1', d.invoice_key) AS id, 'ct' AS _src_system,
       'DQ1.' || d.invoice_key AS _src_record_id, %(org)s AS org_id, 'DQ1' AS rule_id,
       'loader-1' AS rule_version, 'OPEN' AS status, 'MEDIUM' AS severity,
       d.invoice_key AS subject_key, round((o.attrs->>'amount')::numeric, 2) AS value_at_risk_eur,
       d.invoice_key AS invoice_id, NULL::text AS po_item_id, NULL::text AS purchase_order_id,
       NULL::text AS supplier_id
FROM (
    SELECT stg.ct_key('inv', 'sim', si.invoice_id || '.' || si.po_id) AS invoice_key,
           si.invoice_id
    FROM sim_inv AS si
    JOIN sim_dq1 AS q ON q.invoice_id = si.invoice_id
) AS d
JOIN stg.sim_object AS o ON o.object_id = d.invoice_id
ORDER BY id
"""


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SimError(f"expected an integer from the database, got {type(value).__name__}")
    return value


def _insert_new(
    cur: psycopg.Cursor[tuple[object, ...]],
    *,
    target: str,
    temp: str,
    columns: Sequence[str],
) -> TableCounts:
    """Insert the rows whose id is new; an existing id is left alone (ON CONFLICT DO NOTHING)."""
    names = ", ".join(columns)
    cur.execute(
        f"WITH ins AS (INSERT INTO {target} ({names}) SELECT {names} FROM {temp} "  # noqa: S608
        "ON CONFLICT (id) DO NOTHING RETURNING 1) SELECT count(*) FROM ins"
    )
    inserted = _int(_row(cur)[0])
    cur.execute(f"SELECT count(*) FROM {temp}")  # noqa: S608
    total = _int(_row(cur)[0])
    return TableCounts(inserted=inserted, updated=0, unchanged=total - inserted)


def _row(cur: psycopg.Cursor[tuple[object, ...]]) -> tuple[object, ...]:
    row = cur.fetchone()
    if row is None:
        raise SimError("the statement returned no row")
    return row


def _table_rows(
    cur: psycopg.Cursor[tuple[object, ...]], table: str, *, load_id: str, loaded_at: datetime
) -> tuple[list[str], list[tuple[object, ...]]]:
    cur.execute(SIM_SQL[table], {"org": ORG_ID})
    if cur.description is None:
        raise SimError(f"no columns from the {table} select")
    names = [column.name for column in cur.description]
    rows: list[tuple[object, ...]] = []
    for raw in cur.fetchall():
        values = dict(zip(names, raw, strict=True))
        values["_load_id"] = load_id
        values["_loaded_at"] = loaded_at
        values["_ont_hash"] = hash_row(TYPE_NAME[table], values)
        rows.append(tuple(values[name] for name in (*names, "_load_id", "_loaded_at", "_ont_hash")))
    return [*names, "_load_id", "_loaded_at", "_ont_hash"], rows


def _merge_table(
    cur: psycopg.Cursor[tuple[object, ...]], table: str, *, load_id: str, loaded_at: datetime
) -> TableCounts:
    columns, rows = _table_rows(cur, table, load_id=load_id, loaded_at=loaded_at)
    target = f"ont.{table}"
    temp = _fresh_temp(cur, target)
    copy_rows(cur, temp, columns, rows)
    counts = merge(
        cur,
        target=target,
        temp=temp,
        columns=columns,
        key="id",
        compare=("_ont_hash", *LINK_COLUMNS[table]),
    )
    missing = stale(cur, target=target, temp=temp, key="id", scope_sql="_src_system = 'sim'")
    return TableCounts(
        inserted=counts.inserted,
        updated=counts.updated,
        unchanged=counts.unchanged,
        stale=missing,
    )


def build(conn: Conn, *, load_id: str, loaded_at: datetime) -> dict[str, TableCounts]:
    """Write the simulated log into ont, in TABLE_ORDER. Needs stage() and dq_bpi.apply first."""
    cur = conn.cursor()
    for name in CTX_TABLES:
        cur.execute(f"DROP TABLE IF EXISTS pg_temp.{name}")
    for statement in CTX_SQL:
        cur.execute(statement)
    cur.execute(CHECK_ONE_ORDER_SQL)
    if _int(_row(cur)[0]) > 0:
        raise SimError("an event names two orders: the loader does not handle that yet")

    counts: dict[str, TableCounts] = {}
    _drop_temp(cur, "ont.organization")  # a second build in one transaction (tests) finds it there
    counts["ont.organization"] = ensure_org(cur, load_id=load_id, loaded_at=loaded_at)
    for table in TABLE_ORDER:
        if table in ("organization", "event_object", "exception"):
            continue
        counts[f"ont.{table}"] = _merge_table(cur, table, load_id=load_id, loaded_at=loaded_at)

    cur.execute(EVENT_OBJECT_SQL, {"load_id": load_id, "loaded_at": loaded_at})
    candidates, inserted = (_int(value) for value in _row(cur))
    counts["ont.event_object"] = TableCounts(
        inserted=inserted, updated=0, unchanged=candidates - inserted
    )

    cur.execute(EXCEPTION_SQL, {"org": ORG_ID})
    if cur.description is None:
        raise SimError("no columns from the exception select")
    names = [column.name for column in cur.description]
    rows: list[tuple[object, ...]] = []
    for raw in cur.fetchall():
        values = dict(zip(names, raw, strict=True))
        values["_load_id"] = load_id
        values["_loaded_at"] = loaded_at
        values["_ont_hash"] = hash_row(TYPE_NAME["exception"], values)
        rows.append(tuple(values[name] for name in (*names, "_load_id", "_loaded_at", "_ont_hash")))
    columns = [*names, "_load_id", "_loaded_at", "_ont_hash"]
    temp = _fresh_temp(cur, "ont.exception")
    copy_rows(cur, temp, columns, rows)
    counts["ont.exception"] = _insert_new(cur, target="ont.exception", temp=temp, columns=columns)
    return counts


# ─── answers: the exercises of ONTOLOGY_REQUIREMENTS §5, over ont only ───────────────────────────

ANSWER_PREFIX: Final[str] = """
WITH held AS (
    SELECT p.id AS po_id, p.supplier_id, p.document_no,
           abs(coalesce((SELECT sum(i.amount_eur)
                         FROM ont.invoice AS i
                         JOIN ont.po_item AS pi ON pi.id = i.po_item_id
                         WHERE pi.purchase_order_id = p.id), 0) - p.grand_total_eur)
               > %(tolerance)s AS is_held
    FROM ont.purchase_order AS p
    WHERE p._src_system = 'sim'
), order_invoices AS (
    SELECT pi.purchase_order_id AS po_id, i.id AS invoice_id, i.supplier_invoice_no
    FROM ont.invoice AS i
    JOIN ont.po_item AS pi ON pi.id = i.po_item_id
    WHERE i._src_system = 'sim'
), reused AS (
    SELECT supplier_invoice_no
    FROM ont.invoice
    WHERE _src_system = 'sim'
    GROUP BY supplier_invoice_no
    HAVING count(*) > 1
), paid_numbers AS (
    -- an order counts as paid when one of its invoice numbers has a payment (the source reuses
    -- numbers across orders, so the payment's own order link is not used here)
    SELECT DISTINCT i.supplier_invoice_no
    FROM ont.payment AS p
    JOIN ont.invoice AS i ON i.id = p.invoice_id
    WHERE p._src_system = 'sim'
), paid_orders AS (
    SELECT DISTINCT oi.po_id
    FROM order_invoices AS oi
    WHERE oi.supplier_invoice_no IN (SELECT supplier_invoice_no FROM paid_numbers)
), mismatch_orders AS (
    SELECT DISTINCT eo.object_key AS po_id
    FROM ont.event_object AS eo
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE pe._src_system = 'sim' AND pe.activity = 'Three-way Match - Mismatch Found'
      AND eo.qualifier = 'order'
)
"""

ANSWER_SQL: Final[dict[str, str]] = {
    "orders": "SELECT count(*), count(*) FILTER (WHERE NOT is_held), "
    "count(*) FILTER (WHERE is_held) FROM held",
    "po3411": "SELECT is_held, supplier_id FROM held WHERE document_no = 'PO3411'",
    "mismatch_events": "SELECT count(*) FROM ont.process_event "
    "WHERE _src_system = 'sim' AND activity = 'Three-way Match - Mismatch Found'",
    "mismatch_orders": "SELECT count(*) FROM mismatch_orders",
    "mismatch_and_held": "SELECT count(*) FROM held AS h JOIN mismatch_orders AS m "
    "ON m.po_id = h.po_id WHERE h.is_held",
    "held_two_invoices": "SELECT count(*) FROM held AS h WHERE h.is_held AND "
    "(SELECT count(*) FROM order_invoices AS oi WHERE oi.po_id = h.po_id) >= 2",
    "reused_invoice_numbers": "SELECT count(*) FROM reused",
    "held_touching_reused": "SELECT count(*) FROM held AS h WHERE h.is_held AND EXISTS "
    "(SELECT 1 FROM order_invoices AS oi JOIN reused AS r "
    "ON r.supplier_invoice_no = oi.supplier_invoice_no WHERE oi.po_id = h.po_id)",
    "held_with_neither": "SELECT count(*) FROM held AS h WHERE h.is_held AND NOT EXISTS "
    "(SELECT 1 FROM order_invoices AS oi JOIN reused AS r "
    "ON r.supplier_invoice_no = oi.supplier_invoice_no WHERE oi.po_id = h.po_id) AND "
    "(SELECT count(*) FROM order_invoices AS oi WHERE oi.po_id = h.po_id) < 2",
    "held_paid": "SELECT count(*) FROM held AS h WHERE h.is_held AND "
    "h.po_id IN (SELECT po_id FROM paid_orders)",
    # days early = whole days from payment to the due time (floor, as timedelta.days). ont.invoice
    # keeps only the due date, so the due time comes from the staged invoice object.
    "payments": "SELECT count(*), count(*) FILTER (WHERE d.exact < 0), "
    "min(d.days), max(d.days) FROM ("
    "SELECT extract(epoch FROM (((o.attrs->>'due_date')::timestamp AT TIME ZONE 'UTC') "
    "- p.cleared_at)) / 86400 AS exact, "
    "floor(extract(epoch FROM (((o.attrs->>'due_date')::timestamp AT TIME ZONE 'UTC') "
    "- p.cleared_at)) / 86400)::integer AS days "
    "FROM ont.payment AS p "
    "JOIN ont.invoice AS i ON i.id = p.invoice_id "
    "JOIN stg.sim_object AS o ON o.object_id = split_part(i._src_record_id, '.', 1) "
    "WHERE p._src_system = 'sim') AS d",
    "rating": "SELECT s.rating, count(*), count(*) FILTER (WHERE h.is_held) "
    "FROM ont.process_event AS ev "
    "JOIN ont.event_object AS eo_o ON eo_o.event_id = ev.id AND eo_o.qualifier = 'order' "
    "JOIN ont.event_object AS eo_s ON eo_s.event_id = ev.id AND eo_s.qualifier = 'supplier' "
    "JOIN ont.supplier AS s ON s.id = eo_s.object_key "
    "JOIN held AS h ON h.po_id = eo_o.object_key "
    "WHERE ev._src_system = 'sim' AND ev.activity = 'Send PO to Supplier' "
    "GROUP BY s.rating",
    "dq1_rows": "SELECT count(*) FROM ont.exception WHERE rule_id = 'DQ1'",
    "dq1_invoice_numbers": "SELECT count(DISTINCT i.supplier_invoice_no) FROM ont.exception AS x "
    "JOIN ont.invoice AS i ON i.id = x.invoice_id WHERE x.rule_id = 'DQ1'",
}


def _query(
    conn: Conn, name: str, *, tolerance: Decimal = HOLD_TOLERANCE_EUR
) -> list[tuple[object, ...]]:
    with conn.cursor() as cursor:
        cursor.execute(ANSWER_PREFIX + ANSWER_SQL[name], {"tolerance": tolerance})
        return [tuple(row) for row in cursor.fetchall()]


def answers(conn: Conn) -> ExerciseAnswers:
    """Exercises 1 to 4 and the DQ1 rows, answered from ont (ONTOLOGY_REQUIREMENTS §5 figures)."""
    total, ok, hold = (_int(value) for value in _query(conn, "orders")[0])
    po = _query(conn, "po3411")
    po3411_ok = bool(po) and po[0][0] is False
    po3411_supplier = str(po[0][1]) if po else ""
    _, late, least, most = _query(conn, "payments")[0]
    rating: dict[str, tuple[int, int]] = {}
    for name, total_sends, held_sends in _query(conn, "rating"):
        rating[str(name)] = (_int(held_sends), _int(total_sends))
    return ExerciseAnswers(
        orders=total,
        ok=ok,
        hold=hold,
        po3411_ok=po3411_ok,
        po3411_supplier=po3411_supplier,
        mismatch_events=_int(_query(conn, "mismatch_events")[0][0]),
        mismatch_orders=_int(_query(conn, "mismatch_orders")[0][0]),
        mismatch_and_held=_int(_query(conn, "mismatch_and_held")[0][0]),
        held_two_invoices=_int(_query(conn, "held_two_invoices")[0][0]),
        reused_invoice_numbers=_int(_query(conn, "reused_invoice_numbers")[0][0]),
        held_touching_reused=_int(_query(conn, "held_touching_reused")[0][0]),
        held_with_neither=_int(_query(conn, "held_with_neither")[0][0]),
        held_paid=_int(_query(conn, "held_paid")[0][0]),
        payment_links=_int(_query(conn, "payments")[0][0]),
        late_payments=_int(late),
        min_days_early=_int(least),
        max_days_early=_int(most),
        rating=rating,
        dq1_rows=_int(_query(conn, "dq1_rows")[0][0]),
        dq1_invoice_numbers=_int(_query(conn, "dq1_invoice_numbers")[0][0]),
    )


def format_answers(found: ExerciseAnswers) -> str:
    rating = ", ".join(
        f"{key} {held}/{total}" for key, (held, total) in sorted(found.rating.items())
    )
    return "\n".join(
        [
            f"orders {found.orders}: OK {found.ok}, HOLD {found.hold}; "
            f"PO3411 OK={found.po3411_ok} supplier={found.po3411_supplier}",
            f"exercise 1: mismatch events {found.mismatch_events} "
            f"on {found.mismatch_orders} orders; "
            f"held and mismatched {found.mismatch_and_held}; held with two invoices "
            f"{found.held_two_invoices}; reused invoice numbers {found.reused_invoice_numbers}; "
            f"held touching reused {found.held_touching_reused}; held with neither "
            f"{found.held_with_neither}; held and paid {found.held_paid}",
            f"exercise 2: payment links {found.payment_links}, late {found.late_payments}, "
            f"days early {found.min_days_early}..{found.max_days_early}",
            f"exercise 4 (held/send): {rating}",
            f"DQ1: rows {found.dq1_rows}, invoice numbers {found.dq1_invoice_numbers}",
        ]
    )


# ─── run ─────────────────────────────────────────────────────────────────────────────────────────


def run_load(conn: Conn, *, path: Path, load_id: str, now: datetime) -> dict[str, TableCounts]:
    """Parse, stage, flag, build. The caller commits (or rolls back) the whole batch."""
    log = parse(path)
    counts = dict(stage(conn, log, load_id=load_id, loaded_at=now))
    counts["dq_bpi.sim_event"] = dq_bpi.apply(conn, table="sim_event", future_after=load_day(now))
    counts.update(build(conn, load_id=load_id, loaded_at=now))
    return counts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load the simulated P2P log (Phase 3, task 3.5).")
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT / "data" / "raw", help="the data/raw directory"
    )
    args = parser.parse_args(argv)
    from ct_loader import land  # task 3.3; imported here so this module stands without it

    now = datetime.now(UTC)
    load_id = new_load_id("sim_p2p", now)
    conn = connect_loader()
    try:
        digest = land.verify(conn, args.root, RELATIVE_PATH)
        start_run(
            conn,
            step="sim_p2p",
            load_id=load_id,
            started_at=now,
            source_system=SOURCE,
            file_sha256=digest,
        )
        conn.commit()
        try:
            counts = run_load(conn, path=args.root / RELATIVE_PATH, load_id=load_id, now=now)
            conn.commit()
        except Exception:
            conn.rollback()
            finish_run(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
        finish_run(conn, load_id=load_id, status="ok", counts=counts, finished_at=datetime.now(UTC))
        conn.commit()
        found = answers(conn)
        conn.commit()
    finally:
        conn.close()
    print(format_counts(counts))
    print(f"no change: {is_noop(counts)}")
    print(format_answers(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
