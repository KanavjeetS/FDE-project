"""Postgres CDC connector, watermark-only (Phase 1, task 1.5; ADR-10 gap 11).

Phase 1 reads an append-only change file in LSN order, one JSON object per line with lsn, table,
op, row and updated_at. Each change is one version of one row: source_uri is "<table>/<primary
key>" and source_version is the LSN. The cursor is the line position, so a rerun never re-reads an
applied change. A line that cannot be read, or that does not match the table, the operation or the
primary key, is dead-lettered with its position and the run moves on. Live logical replication
(slots, the live LSN) arrives in Phase 4; the record shape does not change then.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import read_regular_file
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "postgres_cdc"
OPS = frozenset({"insert", "update", "delete"})


def _canonical(event: dict[str, object]) -> bytes:
    return json.dumps(event, sort_keys=True, separators=(",", ":")).encode("utf-8")


class PostgresCdcConnector:
    name = SOURCE

    def __init__(
        self,
        changes: Path,
        *,
        table: str,
        primary_key: str,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._changes = changes
        self._table = table
        self._primary_key = primary_key
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [self._changes.name]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = int(cursor) if cursor is not None else 0
        try:
            lines = read_regular_file(self._changes).splitlines()
        except OSError as exc:
            error = f"could not read change file: {type(exc).__name__}"
            yield RecordError(source_uri=self._changes.name, error=error, cursor=str(after))
            return
        for position, raw in enumerate(lines, start=1):
            if position <= after or not raw.strip():
                continue
            yield self._read_one(position, raw)

    def _read_one(self, position: int, raw: bytes) -> Item:
        cursor = str(position)
        where = f"{self._table}/line {position}"
        try:
            event: object = json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            return RecordError(source_uri=where, error=f"invalid JSON: {exc}", cursor=cursor)
        if not isinstance(event, dict):
            return RecordError(source_uri=where, error="change is not a JSON object", cursor=cursor)
        problem = self._problem(event)
        if problem is not None:
            return RecordError(source_uri=where, error=problem, cursor=cursor)
        row = event.get("row")
        key = row.get(self._primary_key) if isinstance(row, dict) else None
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=f"{self._table}/{key}",
            content_hash=sha256_hex(_canonical(event)),
            mime_type="application/json",
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=str(event["lsn"]),
            modified_at=datetime.fromisoformat(str(event["updated_at"])),
            acl_principals=self._acl,
            payload=event,
        )
        return ReadResult(envelope=envelope, cursor=cursor)

    def _problem(self, event: dict[str, object]) -> str | None:
        if event.get("table") != self._table:
            return f"change is for table {event.get('table')!r}, not {self._table!r}"
        if event.get("op") not in OPS:
            return f"unknown op {event.get('op')!r}"
        row = event.get("row")
        if not isinstance(row, dict) or self._primary_key not in row:
            return f"row has no {self._primary_key!r} primary key"
        for field in ("lsn", "updated_at"):
            value = event.get(field)
            if not isinstance(value, str) or not value:
                return f"change lacks {field}"
        try:
            stamp = datetime.fromisoformat(str(event["updated_at"]))
        except ValueError:
            return f"updated_at is not an ISO timestamp: {event['updated_at']!r}"
        if stamp.tzinfo is None:
            return f"updated_at has no timezone: {event['updated_at']!r}"
        return None
