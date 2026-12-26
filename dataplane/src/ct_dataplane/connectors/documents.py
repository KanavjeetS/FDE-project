"""Documents connector: PDF and DOCX converted to text, plus plain text (Phase 1, task 1.5).

Files under one root folder are read in cursor order, like the other file connectors. The
content_hash is the SHA-256 of the original bytes, so a re-run with the same file is a duplicate and
a changed file is a new version. The payload is the converted text. PDF, DOCX and images (JPEG,
PNG, TIFF, BMP, WEBP, GIF) are converted by a Converter. Images are read by OCR inside Docling. The
DoclingConverter loads Docling lazily, so the offline tests never import it.

Conversion failures and unsupported types are dead-lettered per file, and the run continues.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import (
    Mark,
    listing,
    mark_parse,
    mark_text,
    read_regular_file,
)
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "documents"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

IMAGES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
CONVERTED: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    **IMAGES,
}
PLAIN: dict[str, str] = {".txt": "text/plain", ".md": "text/markdown"}


class Converter(Protocol):
    def to_text(self, data: bytes, suffix: str) -> str: ...


class _Unreadable(Exception):
    """A file that cannot become a document. The message says why, for the dead letter."""


class DoclingConverter:
    """Converts PDF and DOCX bytes to Markdown with Docling. Models download on first use."""

    def __init__(self) -> None:
        self._converter: Any | None = None

    def to_text(self, data: bytes, suffix: str) -> str:
        try:
            converter_module = import_module("docling.document_converter")
        except ModuleNotFoundError as exc:
            if exc.name != "docling":
                raise
            raise RuntimeError(
                "binary document conversion requires ct-dataplane[documents]; run make py-install"
            ) from exc

        if self._converter is None:
            self._converter = converter_module.DocumentConverter()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"document{suffix}"
            path.write_bytes(data)
            document = self._converter.convert(path).document
            return str(document.export_to_markdown())


class DocumentsConnector:
    name = SOURCE

    def __init__(
        self,
        root: Path,
        *,
        converter: Converter,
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
        self._converter = converter
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [rel for (_, rel), _, _ in listing(self._root, "*")]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after: Mark | None = mark_parse(cursor)
        for mark, path, problem in listing(self._root, "*"):
            if after is not None and mark <= after:
                continue
            yield self._read_one(mark, path, problem)

    def _read_one(self, mark: Mark, path: Path, problem: str | None) -> Item:
        rel = mark[1]
        cursor = mark_text(mark)
        if problem is not None:
            return RecordError(source_uri=rel, error=problem, cursor=cursor)
        suffix = path.suffix.lower()
        if suffix not in CONVERTED and suffix not in PLAIN:
            return RecordError(
                source_uri=rel,
                error=f"unsupported document type: {suffix or 'no extension'}",
                cursor=cursor,
            )
        try:
            data = read_regular_file(path)
            text = self._text(data, suffix)
        except (OSError, _Unreadable) as exc:
            return RecordError(source_uri=rel, error=str(exc), cursor=cursor)
        mime = CONVERTED.get(suffix) or PLAIN[suffix]
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=rel,
            content_hash=sha256_hex(data),
            mime_type=mime,
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=str(mark[0]),
            modified_at=_EPOCH + timedelta(microseconds=mark[0] // 1_000),
            acl_principals=self._acl,
            payload={"text": text},
        )
        return ReadResult(envelope=envelope, cursor=cursor)

    def _text(self, data: bytes, suffix: str) -> str:
        if suffix in PLAIN:
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise _Unreadable("not UTF-8 text") from exc
        try:
            return self._converter.to_text(data, suffix)
        except Exception as exc:  # any converter failure is dead-lettered for this file
            raise _Unreadable(f"conversion failed: {type(exc).__name__}: {exc}") from exc
