"""Shared row logic for the watermark connectors (Phase 1, task 1.5; docs/CONNECTORS.md).

A watermark connector reads rows whose watermark column is at or after the saved cursor. Rows that
share the boundary watermark are read again on purpose, and the content-hash de-duplication absorbs
the repeat (rule 2: a crash repeats the batch and de-duplication absorbs it). A watermark that is
not "YYYY-MM-DD HH:MM:SS" cannot be ordered, so that row is dead-lettered and the cursor is left
where it was; it stays flagged on every run until the source is fixed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.envelope import Envelope, sha256_hex

WATERMARK_FORMAT = "%Y-%m-%d %H:%M:%S"


def row_items(
    rows: Sequence[Mapping[str, object]],
    *,
    source: str,
    table: str,
    primary_key: str,
    watermark: str,
    after: str,
    acl_principals: tuple[str, ...],
    load_id: str,
    ingested_at: datetime,
) -> Iterator[Item]:
    """One item per row at or after `after`, in source order. `after` is "" to read everything."""
    for position, row in enumerate(rows, start=1):
        value = str(row.get(watermark))
        try:
            stamp = datetime.strptime(value, WATERMARK_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            error = f"{watermark} is not 'YYYY-MM-DD HH:MM:SS': {value!r}"
            yield RecordError(source_uri=f"{table} row {position}", error=error, cursor=after)
            continue
        if value < after:
            continue
        key = row.get(primary_key)
        if key is None or str(key) == "":
            error = f"row has no {primary_key!r} primary key"
            yield RecordError(source_uri=f"{table} row {position}", error=error, cursor=value)
            continue
        payload: dict[str, object] = {"table": table, "row": dict(row)}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        yield ReadResult(
            envelope=Envelope(
                source_system=source,
                source_uri=f"{table}/{key}",
                content_hash=sha256_hex(canonical.encode("utf-8")),
                mime_type="application/json",
                ingested_at=ingested_at,
                load_id=load_id,
                source_version=value,
                modified_at=stamp,
                acl_principals=acl_principals,
                payload=payload,
            ),
            cursor=value,
        )
