"""Streaming XES stager into stg.bpi_case and stg.bpi_event (Phase 3, task 3.4).

The file is read with iterparse. Each trace is built when its end tag arrives, then its elements are
cleared, so memory stays flat across 1.6 million events. Traces are written in batches of whole
traces, one transaction per batch: a crash loses at most one batch and a re-run is safe, because
every write is an upsert that changes a row only when its _row_hash differs.

Keep the dirt: source values are stored as written. Timestamps are parsed only to build occurred_at;
ts_raw keeps the text. Out-of-range dates and tied timestamps are flagged later by dq_bpi (3.7),
never changed here. The file is hash-checked against data/raw/manifest.jsonl (land.verify) before
the CLI stages it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final
from xml.etree import ElementTree as ET

import psycopg
from psycopg.types.json import Jsonb

from ct_dataplane.db import REPO_ROOT
from ct_loader import land, runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts, format_counts
from ct_loader.upsert import copy_rows, merge, stale, temp_like

Conn = psycopg.Connection[tuple[object, ...]]

CASE_TABLE: Final[str] = "stg.bpi_case"
EVENT_TABLE: Final[str] = "stg.bpi_event"
RAW_ROOT: Final[Path] = REPO_ROOT / "data" / "raw"
DEFAULT_RELATIVE: Final[str] = "bpi2019/BPI_Challenge_2019.xes"
DEFAULT_BATCH: Final[int] = 50_000
MAX_SEQ: Final[int] = 9999

ATTR_CASE_ID: Final[str] = "concept:name"  # trace
ATTR_PURCH_DOC: Final[str] = "Purchasing Document"
ATTR_ITEM: Final[str] = "Item"
ATTR_COMPANY: Final[str] = "Company"
ATTR_VENDOR: Final[str] = "Vendor"
ATTR_VENDOR_NAME: Final[str] = "Name"
ATTR_DOC_TYPE: Final[str] = "Document Type"
ATTR_ITEM_TYPE: Final[str] = "Item Type"
ATTR_ITEM_CATEGORY: Final[str] = "Item Category"
ATTR_SPEND_AREA: Final[str] = "Spend area text"
ATTR_SUB_SPEND_AREA: Final[str] = "Sub spend area text"
ATTR_SPEND_CLASS: Final[str] = "Spend classification text"
ATTR_GR_BASED_IV: Final[str] = "GR-Based Inv. Verif."
ATTR_GOODS_RECEIPT: Final[str] = "Goods Receipt"
ATTR_SOURCE: Final[str] = "Source"
ATTR_DOC_CATEGORY: Final[str] = "Purch. Doc. Category name"
ATTR_ACTIVITY: Final[str] = "concept:name"  # event
ATTR_TIMESTAMP: Final[str] = "time:timestamp"
ATTR_USER: Final[str] = "User"
ATTR_RESOURCE: Final[str] = "org:resource"
ATTR_NET_WORTH: Final[str] = "Cumulative net worth (EUR)"

_BOOKKEEPING: Final[frozenset[str]] = frozenset(
    {"_load_id", "_loaded_at", "_row_hash", "ts_quality", "tie_group"}
)
_OCCURRED_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%S.%fZ"
_ZERO: Final[TableCounts] = TableCounts(inserted=0, updated=0, unchanged=0)


class StageError(RuntimeError):
    """The file cannot be staged as it is: an attribute is missing or a value is malformed."""


@dataclass(frozen=True)
class CaseRow:
    """The stg.bpi_case source columns in DDL order, plus attrs (every trace attribute)."""

    case_id: str
    purchasing_document: str
    item: str
    company: str
    vendor: str
    vendor_name: str | None
    document_type: str | None
    item_type: str | None
    item_category: str | None
    spend_area_text: str | None
    sub_spend_area_text: str | None
    spend_classification_text: str | None
    gr_based_inv_verif: bool | None
    goods_receipt: bool | None
    source: str | None
    doc_category_name: str | None
    attrs: dict[str, object]


@dataclass(frozen=True)
class EventRow:
    """The stg.bpi_event source columns in DDL order, plus attrs (every event attribute)."""

    event_id: str
    case_id: str
    seq: int
    activity: str
    ts_raw: str
    occurred_at: datetime
    user_code: str | None
    org_resource: str | None
    net_worth_raw: str | None
    net_worth_eur: Decimal | None
    attrs: dict[str, object]


@dataclass(frozen=True)
class Trace:
    case: CaseRow
    events: tuple[EventRow, ...]


CASE_COLUMNS: Final[tuple[str, ...]] = tuple(field.name for field in fields(CaseRow))
EVENT_COLUMNS: Final[tuple[str, ...]] = tuple(field.name for field in fields(EventRow))
CASE_TARGET: Final[tuple[str, ...]] = (*CASE_COLUMNS, "_load_id", "_loaded_at", "_row_hash")
EVENT_TARGET: Final[tuple[str, ...]] = (*EVENT_COLUMNS, "_load_id", "_loaded_at", "_row_hash")


# ─── parsing ──────────────────────────────────────────────────────────────────────────────────


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attributes(element: ET.Element) -> dict[str, object]:
    """Every child attribute as written: its text, or the list of nested values for a list."""
    found: dict[str, object] = {}
    for child in element:
        key = child.get("key")
        if key is None:
            continue
        value = child.get("value")
        if value is not None:
            found[key] = value
        else:
            found[key] = [
                nested.get("value")
                for nested in child.iter()
                if nested is not child and nested.get("value") is not None
            ]
    return found


def _scalar(attrs: Mapping[str, object], key: str) -> str | None:
    value = attrs.get(key)
    return value if isinstance(value, str) else None


def _required(attrs: Mapping[str, object], key: str, where: str) -> str:
    value = _scalar(attrs, key)
    if not value:
        raise StageError(f"{where} has no {key} attribute")
    return value


def _spend(attrs: Mapping[str, object], key: str) -> str | None:
    """An empty spend text is stored as NULL; attrs keeps the empty string."""
    value = _scalar(attrs, key)
    return value if value else None


def _boolean(raw: str | None) -> bool | None:
    if raw is None:
        return None
    lowered = raw.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return None


def _decimal(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _timestamp(raw: str, where: str) -> datetime:
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise StageError(f"{where}: time:timestamp {raw!r} is not ISO 8601") from exc
    return _as_utc(value)


def _event(element: ET.Element, case_id: str, seq: int, where: str) -> EventRow:
    attrs = _attributes(element)
    activity = _required(attrs, ATTR_ACTIVITY, where)
    ts_raw = _required(attrs, ATTR_TIMESTAMP, where)
    net_worth_raw = _scalar(attrs, ATTR_NET_WORTH)
    return EventRow(
        event_id=f"{case_id}.{seq:04d}",
        case_id=case_id,
        seq=seq,
        activity=activity,
        ts_raw=ts_raw,
        occurred_at=_timestamp(ts_raw, where),
        user_code=_scalar(attrs, ATTR_USER),
        org_resource=_scalar(attrs, ATTR_RESOURCE),
        net_worth_raw=net_worth_raw,
        net_worth_eur=_decimal(net_worth_raw),
        attrs=attrs,
    )


def _trace(element: ET.Element, number: int) -> Trace:
    attrs = _attributes(element)
    case_id = _scalar(attrs, ATTR_CASE_ID)
    if not case_id:
        raise StageError(f"trace #{number} has no case id")
    where = f"case {case_id}"
    case = CaseRow(
        case_id=case_id,
        purchasing_document=_required(attrs, ATTR_PURCH_DOC, where),
        item=_required(attrs, ATTR_ITEM, where),
        company=_required(attrs, ATTR_COMPANY, where),
        vendor=_required(attrs, ATTR_VENDOR, where),
        vendor_name=_scalar(attrs, ATTR_VENDOR_NAME),
        document_type=_scalar(attrs, ATTR_DOC_TYPE),
        item_type=_scalar(attrs, ATTR_ITEM_TYPE),
        item_category=_scalar(attrs, ATTR_ITEM_CATEGORY),
        spend_area_text=_spend(attrs, ATTR_SPEND_AREA),
        sub_spend_area_text=_spend(attrs, ATTR_SUB_SPEND_AREA),
        spend_classification_text=_spend(attrs, ATTR_SPEND_CLASS),
        gr_based_inv_verif=_boolean(_scalar(attrs, ATTR_GR_BASED_IV)),
        goods_receipt=_boolean(_scalar(attrs, ATTR_GOODS_RECEIPT)),
        source=_scalar(attrs, ATTR_SOURCE),
        doc_category_name=_scalar(attrs, ATTR_DOC_CATEGORY),
        attrs=attrs,
    )
    events: list[EventRow] = []
    for seq, child in enumerate((c for c in element if _local(c.tag) == "event"), start=1):
        if seq > MAX_SEQ:
            raise StageError(f"{where} has more than {MAX_SEQ} events")
        events.append(_event(child, case_id, seq, where))
    return Trace(case=case, events=tuple(events))


def iter_traces(path: Path) -> Iterator[Trace]:
    """Every trace of the file, in file order. Element trees are cleared as they are consumed."""
    root: ET.Element | None = None
    number = 0
    # The stdlib parser reads local, trusted logs only (ADR-14 item C; same note as xes_ocel).
    for event, element in ET.iterparse(path, events=("start", "end")):  # noqa: S314
        if event == "start":
            if root is None:
                root = element
            continue
        if root is None or _local(element.tag) != "trace":
            continue
        number += 1
        yield _trace(element, number)
        element.clear()
        root.clear()


# ─── hashing and batching ─────────────────────────────────────────────────────────────────────


def _hash_value(value: object) -> object:
    if isinstance(value, datetime):
        return _as_utc(value).strftime(_OCCURRED_FORMAT)
    if isinstance(value, Decimal):
        return str(value)
    return value


def row_hash(values: Mapping[str, object]) -> str:
    """SHA-256 of the source columns of one row. Bookkeeping and DQ columns are not part of it."""
    payload = {
        name: _hash_value(value) for name, value in values.items() if name not in _BOOKKEEPING
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _copy_tuple(
    row: object, columns: tuple[str, ...], load_id: str, loaded_at: datetime
) -> tuple[object, ...]:
    source = {name: getattr(row, name) for name in columns}
    values: list[object] = [
        Jsonb(value) if name == "attrs" else value for name, value in source.items()
    ]
    values.extend([load_id, loaded_at, row_hash(source)])
    return tuple(values)


def _batches(traces: Iterable[Trace], batch_size: int) -> Iterator[list[Trace]]:
    """Whole traces, grouped until a batch holds at least `batch_size` events."""
    batch: list[Trace] = []
    size = 0
    for trace in traces:
        batch.append(trace)
        size += len(trace.events)
        if size >= batch_size:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


def _distinct_cases(traces: Iterable[Trace]) -> Iterator[Trace]:
    """Passes traces through; a case id seen twice stops the run (it would self-overwrite)."""
    seen: set[str] = set()
    for trace in traces:
        case_id = trace.case.case_id
        if case_id in seen:
            raise StageError(f"case {case_id} appears more than once in the file")
        seen.add(case_id)
        yield trace


# ─── staging ──────────────────────────────────────────────────────────────────────────────────


def _start_seen(conn: Conn) -> None:
    """Session tables of the keys this run has staged; the stale counts compare against them."""
    with conn.cursor() as cursor:
        cursor.execute("DROP TABLE IF EXISTS pg_temp.seen_case")
        cursor.execute(
            "CREATE TEMP TABLE seen_case (case_id text NOT NULL) ON COMMIT PRESERVE ROWS"
        )
        cursor.execute("DROP TABLE IF EXISTS pg_temp.seen_event")
        cursor.execute(
            "CREATE TEMP TABLE seen_event (event_id text NOT NULL) ON COMMIT PRESERVE ROWS"
        )
    conn.commit()


def _write_batch(
    conn: Conn, traces: Sequence[Trace], *, load_id: str, loaded_at: datetime
) -> dict[str, TableCounts]:
    """One transaction: cases first (events reference them), then events, then the seen keys."""
    event_rows = [event for trace in traces for event in trace.events]
    with conn.cursor() as cursor:
        case_temp = temp_like(cursor, CASE_TABLE)
        copy_rows(
            cursor,
            case_temp,
            CASE_TARGET,
            (_copy_tuple(t.case, CASE_COLUMNS, load_id, loaded_at) for t in traces),
        )
        case_counts = merge(
            cursor,
            target=CASE_TABLE,
            temp=case_temp,
            columns=CASE_TARGET,
            key="case_id",
            compare=("_row_hash",),
        )
        event_temp = temp_like(cursor, EVENT_TABLE)
        copy_rows(
            cursor,
            event_temp,
            EVENT_TARGET,
            (_copy_tuple(e, EVENT_COLUMNS, load_id, loaded_at) for e in event_rows),
        )
        event_counts = merge(
            cursor,
            target=EVENT_TABLE,
            temp=event_temp,
            columns=EVENT_TARGET,
            key="event_id",
            compare=("_row_hash",),
            keep_on_update=("ts_quality", "tie_group"),
        )
        copy_rows(cursor, "seen_case", ("case_id",), ((t.case.case_id,) for t in traces))
        copy_rows(cursor, "seen_event", ("event_id",), ((e.event_id,) for e in event_rows))
    conn.commit()
    return {CASE_TABLE: case_counts, EVENT_TABLE: event_counts}


def _add(left: TableCounts, right: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=left.inserted + right.inserted,
        updated=left.updated + right.updated,
        unchanged=left.unchanged + right.unchanged,
        stale=left.stale + right.stale,
    )


def stage(
    conn: Conn,
    path: Path,
    *,
    load_id: str,
    loaded_at: datetime,
    batch_size: int = DEFAULT_BATCH,
) -> dict[str, TableCounts]:
    """Stage every trace of the file. Keys: "stg.bpi_case" and "stg.bpi_event"."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, not {batch_size}")
    _start_seen(conn)
    totals: dict[str, TableCounts] = {CASE_TABLE: _ZERO, EVENT_TABLE: _ZERO}
    for batch in _batches(_distinct_cases(iter_traces(path)), batch_size):
        for table, count in _write_batch(conn, batch, load_id=load_id, loaded_at=loaded_at).items():
            totals[table] = _add(totals[table], count)
    with conn.cursor() as cursor:
        totals[CASE_TABLE] = replace(
            totals[CASE_TABLE],
            stale=stale(
                cursor, target=CASE_TABLE, temp="seen_case", key="case_id", scope_sql="TRUE"
            ),
        )
        totals[EVENT_TABLE] = replace(
            totals[EVENT_TABLE],
            stale=stale(
                cursor, target=EVENT_TABLE, temp="seen_event", key="event_id", scope_sql="TRUE"
            ),
        )
    conn.commit()
    return totals


# ─── CLI ──────────────────────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage the BPI 2019 XES (Phase 3, task 3.4).")
    parser.add_argument("--file", type=Path, default=RAW_ROOT / DEFAULT_RELATIVE)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    args = parser.parse_args(argv)
    path: Path = args.file
    try:
        relative = path.resolve().relative_to(RAW_ROOT.resolve()).as_posix()
    except ValueError:
        print(f"stage_xes refused: {path} is not under {RAW_ROOT}", file=sys.stderr)
        return 1
    now = datetime.now(UTC)
    load_id = new_load_id("stage_xes", now)
    conn = connect_loader()
    try:
        digest = land.verify(conn, RAW_ROOT, relative)
        conn.commit()
        runlog.start(
            conn,
            step="stage_xes",
            load_id=load_id,
            started_at=now,
            source_system="bpi",
            file_sha256=digest,
        )
        conn.commit()
        try:
            counts = stage(conn, path, load_id=load_id, loaded_at=now, batch_size=args.batch_size)
            runlog.finish(
                conn,
                load_id=load_id,
                status="ok",
                counts=counts,
                finished_at=datetime.now(UTC),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            runlog.finish(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
    except land.LandError as exc:
        conn.rollback()
        print(f"stage_xes refused: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(format_counts(counts))
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"peak RSS {peak_mib:.0f} MiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
