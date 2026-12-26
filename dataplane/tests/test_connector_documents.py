"""Documents connector tests (Phase 1, task 1.5). Fake converter, no Docling, no model download."""

from __future__ import annotations

import os
import sys
import types
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.documents import DoclingConverter, DocumentsConnector
from ct_dataplane.connectors.filemarks import mark_text
from ct_dataplane.envelope import sha256_hex

INGESTED = datetime(2026, 12, 8, tzinfo=UTC)
ACL = ("group:finance",)
SECOND = 1_000_000_000


class FakeConverter:
    def __init__(self, text: str = "converted text", fail: Exception | None = None) -> None:
        self._text = text
        self._fail = fail
        self.calls: list[tuple[bytes, str]] = []

    def to_text(self, data: bytes, suffix: str) -> str:
        self.calls.append((data, suffix))
        if self._fail is not None:
            raise self._fail
        return self._text


def _write(root: Path, name: str, data: bytes, mtime_ns: int) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _connector(root: Path, converter: FakeConverter) -> DocumentsConnector:
    return DocumentsConnector(
        root,
        converter=converter,
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )


def _results(items: Sequence[object]) -> list[ReadResult]:
    assert all(isinstance(item, ReadResult) for item in items), items
    return [item for item in items if isinstance(item, ReadResult)]


def test_a_pdf_is_converted_and_hashed_on_its_original_bytes(tmp_path: Path) -> None:
    data = b"%PDF-1.4 minimal"
    _write(tmp_path, "invoice.pdf", data, 1_000 * SECOND)
    converter = FakeConverter(text="# Invoice 42")

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    envelope = result.envelope
    assert envelope.source_system == "documents"
    assert envelope.source_uri == "invoice.pdf"
    assert envelope.content_hash == sha256_hex(data)
    assert envelope.mime_type == "application/pdf"
    assert envelope.payload == {"text": "# Invoice 42"}
    assert envelope.blob_ref is None
    assert envelope.source_version == str(1_000 * SECOND)
    assert envelope.modified_at == datetime(1970, 1, 1, 0, 16, 40, tzinfo=UTC)
    assert envelope.acl_principals == ACL
    assert converter.calls == [(data, ".pdf")]


def test_the_suffix_is_matched_case_insensitively_for_docx(tmp_path: Path) -> None:
    _write(tmp_path, "contract.DOCX", b"PK\x03\x04", SECOND)
    converter = FakeConverter(text="Terms")

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    assert result.envelope.mime_type == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert converter.calls == [(b"PK\x03\x04", ".docx")]


def test_plain_text_passes_through_without_the_converter(tmp_path: Path) -> None:
    data = b"hello\nworld\n"
    _write(tmp_path, "notes.txt", data, SECOND)
    converter = FakeConverter()

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    assert result.envelope.payload == {"text": "hello\nworld\n"}
    assert result.envelope.mime_type == "text/plain"
    assert result.envelope.content_hash == sha256_hex(data)
    assert converter.calls == []


def test_a_png_scan_is_converted_by_ocr_with_its_own_mime_type(tmp_path: Path) -> None:
    data = b"\x89PNG\r\n\x1a\nfake-scan"
    _write(tmp_path, "scan.png", data, SECOND)
    converter = FakeConverter(text="Invoice INV-2026-043")

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    assert result.envelope.mime_type == "image/png"
    assert result.envelope.payload == {"text": "Invoice INV-2026-043"}
    assert result.envelope.content_hash == sha256_hex(data)
    assert converter.calls == [(data, ".png")]


def test_an_upper_case_jpg_is_converted_as_a_jpeg(tmp_path: Path) -> None:
    data = b"\xff\xd8\xff\xe0fake-jpeg"
    _write(tmp_path, "PHOTO.JPG", data, SECOND)
    converter = FakeConverter()

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    assert result.envelope.mime_type == "image/jpeg"
    assert converter.calls == [(data, ".jpg")]


@pytest.mark.parametrize(
    ("name", "mime"),
    [("scan.webp", "image/webp"), ("stamp.gif", "image/gif"), ("fax.bmp", "image/bmp")],
)
def test_webp_gif_and_bmp_images_are_converted(tmp_path: Path, name: str, mime: str) -> None:
    _write(tmp_path, name, b"image-bytes", SECOND)
    converter = FakeConverter(text="scanned text")

    (result,) = _results(list(_connector(tmp_path, converter).read_incremental(None)))

    assert result.envelope.mime_type == mime
    assert result.envelope.payload == {"text": "scanned text"}
    assert converter.calls == [(b"image-bytes", Path(name).suffix)]


def test_an_unsupported_type_is_a_record_error(tmp_path: Path) -> None:
    _write(tmp_path, "clip.mp4", b"video", SECOND)
    _write(tmp_path, "README", b"text", 2 * SECOND)

    items = list(_connector(tmp_path, FakeConverter()).read_incremental(None))

    assert isinstance(items[0], RecordError)
    assert items[0].error == "unsupported document type: .mp4"
    assert isinstance(items[1], RecordError)
    assert items[1].error == "unsupported document type: no extension"


def test_a_conversion_failure_is_a_record_error_and_the_run_continues(tmp_path: Path) -> None:
    _write(tmp_path, "broken.pdf", b"%PDF-bad", SECOND)
    _write(tmp_path, "notes.txt", b"fine", 2 * SECOND)
    converter = FakeConverter(fail=RuntimeError("bad xref table"))

    items = list(_connector(tmp_path, converter).read_incremental(None))

    assert isinstance(items[0], RecordError)
    assert items[0].source_uri == "broken.pdf"
    assert items[0].error == "conversion failed: RuntimeError: bad xref table"
    assert items[0].cursor == mark_text((SECOND, "broken.pdf"))
    survivors = [item for item in items if isinstance(item, ReadResult)]
    assert [result.envelope.source_uri for result in survivors] == ["notes.txt"]


def test_text_that_is_not_utf8_is_a_record_error(tmp_path: Path) -> None:
    _write(tmp_path, "latin.md", b"caf\xe9", SECOND)

    (item,) = list(_connector(tmp_path, FakeConverter()).read_incremental(None))

    assert isinstance(item, RecordError)
    assert item.error == "not UTF-8 text"


def test_a_file_that_cannot_be_read_is_a_record_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "locked.txt", b"data", SECOND)

    def denied(path: Path, max_bytes: int = 0) -> bytes:
        raise PermissionError("access denied")

    monkeypatch.setattr("ct_dataplane.connectors.documents.read_regular_file", denied)
    (item,) = list(_connector(tmp_path, FakeConverter()).read_incremental(None))

    assert isinstance(item, RecordError)
    assert item.source_uri == "locked.txt"
    assert "access denied" in item.error


def test_a_resumed_run_skips_files_at_or_before_the_cursor(tmp_path: Path) -> None:
    _write(tmp_path, "a.txt", b"a", SECOND)
    _write(tmp_path, "sub/b.txt", b"b", 2 * SECOND)
    _write(tmp_path, "c.txt", b"c", 3 * SECOND)
    connector = _connector(tmp_path, FakeConverter())

    first = _results(list(connector.read_incremental(None)))
    assert [result.envelope.source_uri for result in first] == ["a.txt", "sub/b.txt", "c.txt"]

    resumed = _results(list(connector.read_incremental(first[1].cursor)))
    assert [result.envelope.source_uri for result in resumed] == ["c.txt"]


def test_discover_lists_every_file_relative_to_the_root(tmp_path: Path) -> None:
    _write(tmp_path, "a.txt", b"a", SECOND)
    _write(tmp_path, "sub/b.pdf", b"%PDF", 2 * SECOND)

    assert _connector(tmp_path, FakeConverter()).discover() == ["a.txt", "sub/b.pdf"]


def test_a_connector_without_principals_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        DocumentsConnector(
            tmp_path,
            converter=FakeConverter(),
            acl_principals=(),
            load_id="load-1",
            ingested_at=INGESTED,
        )


def test_the_docling_converter_writes_the_bytes_and_returns_markdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class FakeDocument:
        def export_to_markdown(self) -> str:
            return "# Invoice"

    class FakeResult:
        document = FakeDocument()

    class FakeDocumentConverter:
        def convert(self, path: Path) -> FakeResult:
            seen["name"] = path.name
            seen["bytes"] = path.read_bytes()
            return FakeResult()

    module = types.ModuleType("docling.document_converter")
    module.DocumentConverter = FakeDocumentConverter  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "docling", types.ModuleType("docling"))
    monkeypatch.setitem(sys.modules, "docling.document_converter", module)

    assert DoclingConverter().to_text(b"%PDF-1.4", ".pdf") == "# Invoice"
    assert seen == {"name": "document.pdf", "bytes": b"%PDF-1.4"}


def test_missing_optional_converter_explains_binary_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def blocked(name: str) -> object:
        assert name == "docling.document_converter"
        raise ModuleNotFoundError("not installed", name="docling")

    monkeypatch.setattr("ct_dataplane.connectors.documents.import_module", blocked)
    with pytest.raises(RuntimeError, match=r"ct-dataplane\[documents\]"):
        DoclingConverter().to_text(b"dummy", ".pdf")
