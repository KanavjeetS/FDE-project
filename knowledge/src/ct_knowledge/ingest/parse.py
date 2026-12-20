"""Parse one landed object into text (PHASE_8_PLAN section 2 step 2, task 8.3).

Prose (txt, md) carries the header written by the corpus: Title, Doc, Kind, Status, Date, Keys,
then Body:. E-mail (eml) carries the same fields as X-CT-* headers. Tables (csv, xlsx) become one
record per row, "column: value; column: value". PDF and PNG scans go through a converter (Docling
in production, see ct_dataplane.connectors.documents). A postgres_cdc change is a JSON row.
"""

from __future__ import annotations

import csv
import email
import email.policy
import io
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Protocol

PROSE_SUFFIXES: Final = frozenset({".txt", ".md"})
TABLE_SUFFIXES: Final = frozenset({".csv", ".xlsx"})
SCAN_SUFFIXES: Final = frozenset({".pdf", ".png"})
_HEADER = re.compile(r"^(Title|Doc|Kind|Status|Date|Keys): ?(.*)$")


class Converter(Protocol):
    """Turns a scanned document into text: Docling in production, a fake in tests."""

    def to_text(self, data: bytes, suffix: str) -> str: ...


@dataclass(frozen=True)
class Parsed:
    """The text of one object and the header fields the pipeline stores."""

    title: str
    doc_id: str | None
    kind: str | None
    status: str
    day: str | None
    keys: tuple[str, ...]
    text: str
    records: tuple[str, ...] = ()


def _keys(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(item for item in raw.split() if item and item != "none")


def _from_fields(fields: Mapping[str, str], body: str) -> Parsed:
    title = fields.get("Title", "").strip()
    text = f"{title}\n{body}".strip() if title else body.strip()
    return Parsed(
        title=title,
        doc_id=fields.get("Doc") or None,
        kind=fields.get("Kind") or None,
        status=fields.get("Status") or "unknown",
        day=fields.get("Date") or None,
        keys=_keys(fields.get("Keys")),
        text=text,
    )


def _parse_prose(text: str) -> Parsed:
    lines = text.splitlines()
    fields: dict[str, str] = {}
    body_from = None
    for position, line in enumerate(lines):
        if line == "Body:":
            body_from = position + 1
            break
        match = _HEADER.match(line)
        if match:
            fields[match.group(1)] = match.group(2)
    if body_from is None:
        return _from_fields({}, text)
    return _from_fields(fields, "\n".join(lines[body_from:]))


def _parse_eml(data: bytes) -> Parsed:
    message = email.message_from_bytes(data, policy=email.policy.default)
    part = message.get_body(preferencelist=("plain",))
    body = part.get_content() if part is not None else ""
    fields = {
        "Title": str(message.get("Subject", "")),
        "Doc": str(message.get("X-CT-Doc", "")),
        "Kind": str(message.get("X-CT-Kind", "")),
        "Status": str(message.get("X-CT-Status", "")),
        "Date": str(message.get("X-CT-Date", "")),
        "Keys": str(message.get("X-CT-Keys", "")),
    }
    return _from_fields(fields, str(body))


def _records(header: list[str], rows: list[list[str]]) -> tuple[str, ...]:
    return tuple(
        "; ".join(f"{name}: {value}" for name, value in zip(header, row, strict=False))
        for row in rows
    )


def _parse_csv(data: bytes) -> Parsed:
    reader = csv.reader(io.StringIO(data.decode("utf-8")))
    rows = [row for row in reader if row]
    if not rows:
        return _from_fields({}, "")
    records = _records(rows[0], rows[1:])
    return Parsed(
        title="",
        doc_id=None,
        kind="table",
        status="unknown",
        day=None,
        keys=(),
        text="\n".join(records),
        records=records,
    )


def _parse_xlsx(data: bytes) -> Parsed:
    from openpyxl import load_workbook  # type: ignore[import-untyped]  # no bundled stubs

    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = [
            ["" if cell is None else str(cell) for cell in row]
            for row in sheet.iter_rows(values_only=True)
        ]
    finally:
        workbook.close()
    if not rows:
        return _from_fields({}, "")
    records = _records(rows[0], rows[1:])
    return Parsed(
        title="",
        doc_id=None,
        kind="table",
        status="unknown",
        day=None,
        keys=(),
        text="\n".join(records),
        records=records,
    )


def parse_file(data: bytes, suffix: str, *, converter: Converter | None = None) -> Parsed:
    """Parse one landed file by its suffix. Scans need a converter (Docling in production)."""
    lowered = suffix.lower()
    if lowered in PROSE_SUFFIXES:
        return _parse_prose(data.decode("utf-8"))
    if lowered == ".eml":
        return _parse_eml(data)
    if lowered == ".csv":
        return _parse_csv(data)
    if lowered == ".xlsx":
        return _parse_xlsx(data)
    if lowered in SCAN_SUFFIXES:
        if converter is None:
            from ct_dataplane.connectors.documents import DoclingConverter

            converter = DoclingConverter()
        return _from_fields({}, converter.to_text(data, lowered))
    raise ValueError(f"unsupported suffix: {suffix!r}")


def parse_change(event: Mapping[str, Any]) -> Parsed:
    """A postgres_cdc supplier_note row: the header fields are columns, the body is the text."""
    row = event["row"]
    if not isinstance(row, Mapping):
        raise ValueError("change has no row")
    title = str(row.get("title", ""))
    body = str(row.get("body", ""))
    text = f"{title}\n{body}".strip() if title else body.strip()
    return Parsed(
        title=title,
        doc_id=str(row["doc_id"]) if row.get("doc_id") else None,
        kind=str(row["kind"]) if row.get("kind") else None,
        status=str(row.get("status") or "unknown"),
        day=str(row["date"]) if row.get("date") else None,
        keys=_keys(str(row["keys"]) if row.get("keys") else None),
        text=text,
    )
