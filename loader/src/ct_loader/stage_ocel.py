"""Streaming OCEL stager into stg.ocel_object, stg.ocel_event and stg.ocel_e2o (Phase 3, task 3.6).

The extracted BPIC19.jsonocel (1.5 GB, OCEL 1.0 JSON) is read with ijson in two passes: first the
events, then the objects (the objects section sits at the end of the file). Each pass yields one
record at a time, so memory stays flat. Rows are written in batches of whole events, one transaction
per batch, with the same upsert rule as stage_xes: a row changes only when its _row_hash differs, so
a second run writes nothing.

Keep the dirt: values are stored as written. Timestamps are parsed only to build occurred_at and
ts_raw keeps the text (the 1948 rows stay). OCEL 1.0 has no qualifier on event-object links, so
stg.ocel_e2o.qualifier is stored as empty text.

The extracted file is checked against the landed archive (bpi2019_ocel/BPIC19.zip): the archive's
SHA-256 must match raw.manifest, and the extracted file must have the archive member's size and
CRC-32 (verify_extracted).
"""

from __future__ import annotations

import argparse
import resource
import sys
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path
from typing import Final

import ijson  # type: ignore[import-untyped]  # no stubs; used only through kvitems
import psycopg
from psycopg.types.json import Jsonb

from ct_dataplane.db import REPO_ROOT
from ct_loader import land, runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts, format_counts
from ct_loader.stage_xes import row_hash
from ct_loader.upsert import copy_rows, merge, stale, temp_like

Conn = psycopg.Connection[tuple[object, ...]]

OBJECT_TABLE: Final[str] = "stg.ocel_object"
EVENT_TABLE: Final[str] = "stg.ocel_event"
E2O_TABLE: Final[str] = "stg.ocel_e2o"
RAW_ROOT: Final[Path] = REPO_ROOT / "data" / "raw"
ARCHIVE_RELATIVE: Final[str] = "bpi2019_ocel/BPIC19.zip"
ARCHIVE_MEMBER: Final[str] = "BPIC19.jsonocel"
DEFAULT_RELATIVE: Final[str] = "bpi2019_ocel/BPIC19.jsonocel"
DEFAULT_BATCH: Final[int] = 50_000
QUALIFIER: Final[str] = ""  # OCEL 1.0 jsonocel has no qualifier on an event-object link
_CRC_CHUNK: Final[int] = 1 << 20
_ZERO: Final[TableCounts] = TableCounts(inserted=0, updated=0, unchanged=0)


class StageError(RuntimeError):
    """The file cannot be staged as it is: a field is missing, malformed, or the file changed."""


@dataclass(frozen=True)
class ObjectRow:
    """One ocel:objects entry: its type and its attributes (ocel:ovmap) as written."""

    object_id: str
    object_type: str
    attrs: dict[str, object]


@dataclass(frozen=True)
class EventRow:
    """One ocel:events entry. attrs is ocel:vmap as written; objects is ocel:omap in file order."""

    event_id: str
    event_type: str
    ts_raw: str
    occurred_at: datetime
    attrs: dict[str, object]
    objects: tuple[str, ...]


OBJECT_COLUMNS: Final[tuple[str, ...]] = tuple(field.name for field in fields(ObjectRow))
EVENT_COLUMNS: Final[tuple[str, ...]] = ("event_id", "event_type", "ts_raw", "occurred_at", "attrs")
E2O_COLUMNS: Final[tuple[str, ...]] = ("event_id", "object_id", "qualifier")
OBJECT_TARGET: Final[tuple[str, ...]] = (*OBJECT_COLUMNS, "_load_id", "_loaded_at", "_row_hash")
EVENT_TARGET: Final[tuple[str, ...]] = (*EVENT_COLUMNS, "_load_id", "_loaded_at", "_row_hash")
E2O_TARGET: Final[tuple[str, ...]] = (*E2O_COLUMNS, "_load_id", "_loaded_at")


# ─── parsing ──────────────────────────────────────────────────────────────────────────────────


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _timestamp(raw: str, where: str) -> datetime:
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise StageError(f"{where}: ocel:timestamp {raw!r} is not ISO 8601") from exc
    return _as_utc(value)


def _object(object_id: str, body: object) -> ObjectRow:
    if not isinstance(body, dict):
        raise StageError(f"object {object_id} is not a JSON object")
    object_type = body.get("ocel:type")
    if not isinstance(object_type, str) or not object_type:
        raise StageError(f"object {object_id} has no ocel:type")
    attrs = body.get("ocel:ovmap") or {}
    if not isinstance(attrs, dict):
        raise StageError(f"object {object_id} has an ocel:ovmap that is not an object")
    return ObjectRow(object_id=object_id, object_type=object_type, attrs=attrs)


def _event(event_id: str, body: object) -> EventRow:
    where = f"event {event_id}"
    if not isinstance(body, dict):
        raise StageError(f"{where} is not a JSON object")
    activity = body.get("ocel:activity")
    if not isinstance(activity, str) or not activity:
        raise StageError(f"{where} has no ocel:activity")
    ts_raw = body.get("ocel:timestamp")
    if not isinstance(ts_raw, str) or not ts_raw:
        raise StageError(f"{where} has no ocel:timestamp")
    attrs = body.get("ocel:vmap") or {}
    if not isinstance(attrs, dict):
        raise StageError(f"{where} has an ocel:vmap that is not an object")
    omap = body.get("ocel:omap") or []
    if not isinstance(omap, list) or not all(isinstance(oid, str) for oid in omap):
        raise StageError(f"{where} has an ocel:omap that is not a list of object ids")
    if len(set(omap)) != len(omap):
        raise StageError(f"{where} lists an object more than once in ocel:omap")
    return EventRow(
        event_id=event_id,
        event_type=activity,
        ts_raw=ts_raw,
        occurred_at=_timestamp(ts_raw, where),
        attrs=attrs,
        objects=tuple(omap),
    )


def iter_objects(path: Path) -> Iterator[ObjectRow]:
    """Every object of the ocel:objects section, in file order, one at a time."""
    with path.open("rb") as handle:
        for object_id, body in ijson.kvitems(handle, "ocel:objects", use_float=True):
            yield _object(object_id, body)


def iter_events(path: Path) -> Iterator[EventRow]:
    """Every event of the ocel:events section, in file order, one at a time."""
    with path.open("rb") as handle:
        for event_id, body in ijson.kvitems(handle, "ocel:events", use_float=True):
            yield _event(event_id, body)


def event_values(row: EventRow) -> dict[str, object]:
    """The source columns of one event, the values its _row_hash is taken over."""
    return {name: getattr(row, name) for name in EVENT_COLUMNS}


def _crc32_of(path: Path) -> int:
    crc = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_CRC_CHUNK):
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def verify_extracted(archive: Path, extracted: Path, *, member: str = ARCHIVE_MEMBER) -> None:
    """The extracted file must be byte-identical to the archive member: same size and CRC-32.

    Only the archive's directory is read; nothing is extracted. Raises StageError otherwise.
    """
    with zipfile.ZipFile(archive) as zipped:
        try:
            info = zipped.getinfo(member)
        except KeyError as exc:
            raise StageError(f"{member} is not in {archive.name}") from exc
    if extracted.stat().st_size != info.file_size:
        raise StageError(f"{extracted.name} differs from {member} in {archive.name} (size)")
    if _crc32_of(extracted) != info.CRC:
        raise StageError(f"{extracted.name} differs from {member} in {archive.name} (CRC-32)")


# ─── batching and rows ────────────────────────────────────────────────────────────────────────


def _copy_tuple(
    row: object, columns: Sequence[str], load_id: str, loaded_at: datetime
) -> tuple[object, ...]:
    source = {name: getattr(row, name) for name in columns}
    values: list[object] = [
        Jsonb(value) if name == "attrs" else value for name, value in source.items()
    ]
    values.extend([load_id, loaded_at, row_hash(source)])
    return tuple(values)


def _e2o_tuples(
    events: Iterable[EventRow], load_id: str, loaded_at: datetime
) -> Iterator[tuple[object, ...]]:
    for event in events:
        for object_id in event.objects:
            yield (event.event_id, object_id, QUALIFIER, load_id, loaded_at)


def _add(left: TableCounts, right: TableCounts) -> TableCounts:
    return TableCounts(
        inserted=left.inserted + right.inserted,
        updated=left.updated + right.updated,
        unchanged=left.unchanged + right.unchanged,
        stale=left.stale + right.stale,
    )


# ─── staging ──────────────────────────────────────────────────────────────────────────────────


def _start_seen(conn: Conn) -> None:
    """Session tables of the keys this run has staged; the stale counts compare against them."""
    with conn.cursor() as cursor:
        for name, columns in (
            ("seen_object", "object_id text NOT NULL"),
            ("seen_event", "event_id text NOT NULL"),
            (
                "seen_e2o",
                "event_id text NOT NULL, object_id text NOT NULL, qualifier text NOT NULL",
            ),
        ):
            cursor.execute(f"DROP TABLE IF EXISTS pg_temp.{name}")
            cursor.execute(f"CREATE TEMP TABLE {name} ({columns}) ON COMMIT PRESERVE ROWS")
    conn.commit()


def _write_objects(
    conn: Conn, batch: Sequence[ObjectRow], *, load_id: str, loaded_at: datetime
) -> TableCounts:
    with conn.cursor() as cursor:
        temp = temp_like(cursor, OBJECT_TABLE)
        copy_rows(
            cursor,
            temp,
            OBJECT_TARGET,
            (_copy_tuple(o, OBJECT_COLUMNS, load_id, loaded_at) for o in batch),
        )
        counts = merge(
            cursor,
            target=OBJECT_TABLE,
            temp=temp,
            columns=OBJECT_TARGET,
            key="object_id",
            compare=("_row_hash",),
        )
        copy_rows(cursor, "seen_object", ("object_id",), ((o.object_id,) for o in batch))
    conn.commit()
    return counts


def _write_events(
    conn: Conn, batch: Sequence[EventRow], *, load_id: str, loaded_at: datetime
) -> dict[str, TableCounts]:
    """One transaction: the events first, then their object links (which reference them)."""
    with conn.cursor() as cursor:
        event_temp = temp_like(cursor, EVENT_TABLE)
        copy_rows(
            cursor,
            event_temp,
            EVENT_TARGET,
            (_copy_tuple(e, EVENT_COLUMNS, load_id, loaded_at) for e in batch),
        )
        event_counts = merge(
            cursor,
            target=EVENT_TABLE,
            temp=event_temp,
            columns=EVENT_TARGET,
            key="event_id",
            compare=("_row_hash",),
        )
        e2o_temp = temp_like(cursor, E2O_TABLE)
        copy_rows(cursor, e2o_temp, E2O_TARGET, _e2o_tuples(batch, load_id, loaded_at))
        # The link has no changing column, so the conflict is DO NOTHING (see keep_on_update).
        e2o_counts = merge(
            cursor,
            target=E2O_TABLE,
            temp=e2o_temp,
            columns=E2O_TARGET,
            key=("event_id", "object_id", "qualifier"),
            compare=("object_id",),
            keep_on_update=("_load_id", "_loaded_at"),
        )
        copy_rows(cursor, "seen_event", ("event_id",), ((e.event_id,) for e in batch))
        copy_rows(
            cursor,
            "seen_e2o",
            E2O_COLUMNS,
            ((e.event_id, oid, QUALIFIER) for e in batch for oid in e.objects),
        )
    conn.commit()
    return {EVENT_TABLE: event_counts, E2O_TABLE: e2o_counts}


def stage(
    conn: Conn,
    path: Path,
    *,
    load_id: str,
    loaded_at: datetime,
    batch_size: int = DEFAULT_BATCH,
) -> dict[str, TableCounts]:
    """Stage every object and event of the extracted file; keys are the three stg.ocel_* tables."""
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, not {batch_size}")
    _start_seen(conn)
    totals: dict[str, TableCounts] = {OBJECT_TABLE: _ZERO, EVENT_TABLE: _ZERO, E2O_TABLE: _ZERO}
    for object_batch in batched(iter_objects(path), batch_size):
        written = _write_objects(conn, object_batch, load_id=load_id, loaded_at=loaded_at)
        totals[OBJECT_TABLE] = _add(totals[OBJECT_TABLE], written)
    for event_batch in batched(iter_events(path), batch_size):
        per_table = _write_events(conn, event_batch, load_id=load_id, loaded_at=loaded_at)
        for table, written in per_table.items():
            totals[table] = _add(totals[table], written)
    with conn.cursor() as cursor:
        for seen in ("seen_object", "seen_event", "seen_e2o"):
            cursor.execute(f"ANALYZE {seen}")
        totals[OBJECT_TABLE] = replace(
            totals[OBJECT_TABLE],
            stale=stale(
                cursor, target=OBJECT_TABLE, temp="seen_object", key="object_id", scope_sql="TRUE"
            ),
        )
        totals[EVENT_TABLE] = replace(
            totals[EVENT_TABLE],
            stale=stale(
                cursor, target=EVENT_TABLE, temp="seen_event", key="event_id", scope_sql="TRUE"
            ),
        )
        totals[E2O_TABLE] = replace(
            totals[E2O_TABLE],
            stale=stale(
                cursor,
                target=E2O_TABLE,
                temp="seen_e2o",
                key=("event_id", "object_id", "qualifier"),
                scope_sql="TRUE",
            ),
        )
    conn.commit()
    return totals


# ─── CLI ──────────────────────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage the BPI 2019 OCEL (Phase 3, task 3.6).")
    parser.add_argument("--file", type=Path, default=RAW_ROOT / DEFAULT_RELATIVE)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    args = parser.parse_args(argv)
    path: Path = args.file
    try:
        path.resolve().relative_to(RAW_ROOT.resolve())
    except ValueError:
        print(f"stage_ocel refused: {path} is not under {RAW_ROOT}", file=sys.stderr)
        return 1
    now = datetime.now(UTC)
    load_id = new_load_id("stage_ocel", now)
    conn = connect_loader()
    try:
        digest = land.verify(conn, RAW_ROOT, ARCHIVE_RELATIVE)
        verify_extracted(RAW_ROOT / ARCHIVE_RELATIVE, path)
        conn.commit()
        runlog.start(
            conn,
            step="stage_ocel",
            load_id=load_id,
            started_at=now,
            source_system="bpi2019_ocel",
            file_sha256=digest,
        )
        conn.commit()
        try:
            counts = stage(conn, path, load_id=load_id, loaded_at=now, batch_size=args.batch_size)
            runlog.finish(
                conn, load_id=load_id, status="ok", counts=counts, finished_at=datetime.now(UTC)
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            runlog.finish(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
    except (land.LandError, StageError) as exc:
        conn.rollback()
        print(f"stage_ocel refused: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    print(format_counts(counts))
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"peak RSS {peak_mib:.0f} MiB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
