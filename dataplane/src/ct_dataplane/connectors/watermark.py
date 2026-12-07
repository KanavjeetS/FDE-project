"""Shared row logic for the watermark connectors (Phase 1, task 1.5; docs/CONNECTORS.md).

A watermark connector reads rows whose watermark column is at or after the saved cursor. Rows that
share the boundary watermark are read again on purpose, and the content-hash de-duplication absorbs
the repeat (rule 2: a crash repeats the batch and de-duplication absorbs it).

Rows are yielded in ascending watermark order, so the cursor only ever moves forward: after each
item it is the watermark of that item, and a crash resumes at the newest row already written.
A watermark is "YYYY-MM-DD HH:MM:SS", with optional microseconds (ERPNext writes them). Any other
value cannot be ordered, so that row is dead-lettered and the cursor is left where it was; it stays
flagged on every run until the source is fixed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.envelope import Envelope, sha256_hex

WATERMARK_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f")
WATERMARK_HINT = "YYYY-MM-DD HH:MM:SS[.ffffff]"


def parse_watermark(value: str) -> datetime | None:
    """The UTC moment a watermark names, or None when it is not in a supported format."""
    for fmt in WATERMARK_FORMATS:
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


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
    """One item per row at or after `after`, oldest watermark first. `after` is "" to read all.

    Raises ValueError when `after` is not a watermark this module wrote, because then the saved
    cursor is unusable and the run must not guess where to resume.
    """
    after_stamp = None
    if after:
        after_stamp = parse_watermark(after)
        if after_stamp is None:
            raise ValueError(f"saved cursor is not a watermark: {after!r}")
    candidates: list[tuple[datetime, str, str, Mapping[str, object]]] = []
    for position, row in enumerate(rows, start=1):
        value = str(row.get(watermark))
        stamp = parse_watermark(value)
        if stamp is None:
            error = f"{watermark} is not '{WATERMARK_HINT}': {value!r}"
            yield RecordError(source_uri=f"{table} row {position}", error=error, cursor=after)
            continue
        if after_stamp is not None and stamp < after_stamp:
            continue
        key = row.get(primary_key)
        if key is None or str(key) == "":
            error = f"row has no {primary_key!r} primary key"
            yield RecordError(source_uri=f"{table} row {position}", error=error, cursor=after)
            continue
        candidates.append((stamp, value, str(key), row))

    candidates.sort(key=lambda candidate: (candidate[0], candidate[2]))
    for stamp, value, key, row in candidates:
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
