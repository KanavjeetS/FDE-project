"""Tabular connector: CSV files in a directory (Phase 1, task 1.5; docs/CONNECTORS.md).

Each file version is one envelope: the header and every row as the source wrote them, with the
file's SHA-256 as content_hash. A file whose rows do not match its header is dead-lettered whole,
with the line number, and the other files still load. Column types are not checked here: typed
landing into stg is a later step, so a value such as "abc" in an amount column is kept as given.

Cursor: "<mtime_ns>|<relative path>" of the last file handled. Files are read in that order, so a
changed file is picked up again and an unchanged one is not.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "tabular"
MIME = "text/csv"

Mark = tuple[int, str]


def _mark_text(mark: Mark) -> str:
    return f"{mark[0]}|{mark[1]}"


def _mark_parse(cursor: str | None) -> Mark | None:
    if cursor is None:
        return None
    mtime, _, rel = cursor.partition("|")
    return (int(mtime), rel)


def _parse_csv(data: bytes) -> dict[str, object]:
    reader = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    records = [(line, row) for line, row in enumerate(reader, start=1) if row]
    if not records:
        raise ValueError("file has no header row")
    _, header = records[0]
    if any(not name.strip() for name in header) or len(set(header)) != len(header):
        raise ValueError("header names must be non-blank and unique")
    body: list[dict[str, str]] = []
    for line, row in records[1:]:
        if len(row) != len(header):
            raise ValueError(f"line {line}: expected {len(header)} fields, got {len(row)}")
        body.append(dict(zip(header, row, strict=True)))
    return {"columns": header, "rows": body}


class TabularConnector:
    name = SOURCE

    def __init__(
        self,
        root: Path,
        *,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._root = root
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def _listing(self) -> list[tuple[Mark, Path]]:
        found = []
        for path in self._root.rglob("*.csv"):
            if path.is_file():
                rel = path.relative_to(self._root).as_posix()
                found.append(((path.stat().st_mtime_ns, rel), path))
        return sorted(found, key=lambda entry: entry[0])

    def discover(self) -> Iterable[str]:
        return [mark[1] for mark, _ in self._listing()]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = _mark_parse(cursor)
        for mark, path in self._listing():
            if after is not None and mark <= after:
                continue
            yield self._read_one(mark, path)

    def _read_one(self, mark: Mark, path: Path) -> Item:
        cursor = _mark_text(mark)
        rel = mark[1]
        data = path.read_bytes()
        try:
            payload = _parse_csv(data)
        except (ValueError, csv.Error) as exc:
            return RecordError(source_uri=rel, error=str(exc), cursor=cursor)
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=rel,
            content_hash=sha256_hex(data),
            mime_type=MIME,
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=str(mark[0]),
            modified_at=datetime.fromtimestamp(mark[0] / 1_000_000_000, tz=UTC),
            acl_principals=self._acl,
            payload=payload,
        )
        return ReadResult(envelope=envelope, cursor=cursor)
