"""GLEIF LEI extract connector (Phase 1, task 1.5; docs/CONNECTORS.md).

A GLEIF extract is CSV, one row per legal entity. Each LEI must have the ISO 17442 shape (20
characters, upper-case letters and digits) and pass the MOD 97-10 check, so a mistyped LEI
dead-letters the whole file with its line. Synthetic LEIs carry the tag assigned_for_teaching and
are never presented as real entities; the tag travels with each record.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import (
    Mark,
    listing,
    mark_parse,
    mark_text,
    read_regular_file,
)
from ct_dataplane.connectors.tabular import parse_csv
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "gleif"
MIME = "text/csv"
LEI_SHAPE = re.compile(r"^[A-Z0-9]{20}$")


def lei_is_valid(lei: str) -> bool:
    """ISO 17442: the shape, then MOD 97-10 over the digit string, which must leave remainder 1."""
    if LEI_SHAPE.match(lei) is None:
        return False
    return int("".join(str(int(ch, 36)) for ch in lei)) % 97 == 1


def _gleif(data: bytes) -> dict[str, object]:
    columns, rows = parse_csv(data)
    if "LEI" not in columns:
        raise ValueError("no LEI column")
    for line, row in enumerate(rows, start=2):
        if not lei_is_valid(row["LEI"]):
            raise ValueError(f"line {line}: invalid LEI {row['LEI']!r}")
    return {"format": "GLEIF-LEI", "columns": columns, "records": rows}


class GleifConnector:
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

    def discover(self) -> Iterable[str]:
        return [mark[1] for mark, _, _ in listing(self._root, "*.csv")]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = mark_parse(cursor)
        for mark, path, problem in listing(self._root, "*.csv"):
            if after is not None and mark <= after:
                continue
            yield self._read_one(mark, path, problem)

    def _read_one(self, mark: Mark, path: Path, problem: str | None) -> Item:
        cursor = mark_text(mark)
        rel = mark[1]
        if problem is not None:
            return RecordError(source_uri=rel, error=problem, cursor=cursor)
        try:
            data = read_regular_file(path)
        except OSError as exc:
            return RecordError(
                source_uri=rel, error=f"could not read file: {type(exc).__name__}", cursor=cursor
            )
        try:
            payload = _gleif(data)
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
