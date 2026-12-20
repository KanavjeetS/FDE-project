"""Task 8.3: parse, chunk, de-duplicate, embed (with cache) and link (PHASE_8_PLAN D2, D4, D12).

Offline: the embedder is a deterministic fake, and the database is a fake connection. The model is
never loaded here (the real model smoke runs under `python -m ct_knowledge.ingest.embed`).
"""

from __future__ import annotations

import hashlib
import io
import json
import random
from collections.abc import Sequence
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from openpyxl import Workbook

from ct_knowledge.ingest import chunk as chunk_mod
from ct_knowledge.ingest import embed as embed_mod
from ct_knowledge.ingest import link as link_mod
from ct_knowledge.ingest import parse as parse_mod
from ct_knowledge.ingest.chunk import TARGET_TOKENS, chunk_records, chunk_text, numbers_sig
from ct_knowledge.ingest.dedup import Member, canonical_key, exact_hash, near_groups
from ct_knowledge.ingest.embed import (
    DIM,
    HF_REPO,
    MODEL_ID,
    PINNED_REVISION,
    EmbedResult,
    FastEmbedder,
    HashEmbedder,
    MemoryCache,
    PgEmbeddingCache,
    embed_texts,
    snapshot_dir,
    text_hash,
)
from ct_knowledge.ingest.link import KeyIndex, candidates, link, load_index

HEADER = (
    "Title: Contract CTR-00001 Acme\nDoc: DOC-000001\nKind: contract\nStatus: signed\n"
    "Date: 2025-03-14\nKeys: sup.bpi.vendorID_0001 po.bpi.companyID_0000.2000000001\nBody:\n"
)


# Parse ---------------------------------------------------------------------------------------


def test_prose_header_fields_and_body_are_read() -> None:
    parsed = parse_mod.parse_file((HEADER + "Net 30 days.\n").encode("utf-8"), ".md")
    assert parsed.title == "Contract CTR-00001 Acme"
    assert parsed.doc_id == "DOC-000001"
    assert parsed.kind == "contract"
    assert parsed.status == "signed"
    assert parsed.day == "2025-03-14"
    assert parsed.keys == ("sup.bpi.vendorID_0001", "po.bpi.companyID_0000.2000000001")
    assert parsed.text == "Contract CTR-00001 Acme\nNet 30 days."
    assert parsed.records == ()


def test_prose_without_a_header_is_all_body() -> None:
    parsed = parse_mod.parse_file(b"Just some text.\n", ".txt")
    assert parsed.title == "" and parsed.doc_id is None and parsed.keys == ()
    assert parsed.status == "unknown"
    assert parsed.text == "Just some text."


def test_keys_none_means_no_keys() -> None:
    parsed = parse_mod.parse_file(
        HEADER.replace("sup.bpi.vendorID_0001 po.bpi.companyID_0000.2000000001", "none").encode(
            "utf-8"
        ),
        ".txt",
    )
    assert parsed.keys == ()


def test_eml_headers_and_plain_body_are_read() -> None:
    message = EmailMessage()
    message["Subject"] = "PO follow-up"
    message["X-CT-Doc"] = "DOC-000009"
    message["X-CT-Kind"] = "po_email"
    message["X-CT-Status"] = "approved"
    message["X-CT-Date"] = "2025-01-02"
    message["X-CT-Keys"] = "sup.bpi.vendorID_0003"
    message.set_content("Total EUR 1,200.00.\n")
    parsed = parse_mod.parse_file(message.as_bytes(), ".eml")
    assert parsed.title == "PO follow-up"
    assert parsed.doc_id == "DOC-000009"
    assert parsed.status == "approved"
    assert parsed.keys == ("sup.bpi.vendorID_0003",)
    assert "Total EUR 1,200.00." in parsed.text


def test_csv_rows_become_records() -> None:
    data = "vendor_code,name\nvendorID_0001,vendor_0001\nvendorID_0002,vendor_0002\n".encode(
        "ascii"
    )
    parsed = parse_mod.parse_file(data, ".csv")
    assert parsed.records == (
        "vendor_code: vendorID_0001; name: vendor_0001",
        "vendor_code: vendorID_0002; name: vendor_0002",
    )
    assert parsed.text == "\n".join(parsed.records)


def test_xlsx_rows_become_records() -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["document_no", "grand_total_eur"])
    sheet.append(["2000000001", 1200.5])
    sheet.append(["2000000002", None])
    buffer = io.BytesIO()
    workbook.save(buffer)
    parsed = parse_mod.parse_file(buffer.getvalue(), ".xlsx")
    assert parsed.records == (
        "document_no: 2000000001; grand_total_eur: 1200.5",
        "document_no: 2000000002; grand_total_eur: ",
    )


class _FakeConverter:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[tuple[bytes, str]] = []

    def to_text(self, data: bytes, suffix: str) -> str:
        self.calls.append((data, suffix))
        return self.text


def test_pdf_and_png_go_through_the_converter() -> None:
    converter = _FakeConverter("Scanned page with EUR 40.00.")
    parsed = parse_mod.parse_file(b"%PDF-1.4 bytes", ".pdf", converter=converter)
    assert parsed.text == "Scanned page with EUR 40.00."
    assert converter.calls == [(b"%PDF-1.4 bytes", ".pdf")]
    parse_mod.parse_file(b"\x89PNG", ".PNG", converter=converter)
    assert converter.calls[-1][1] == ".png"


def test_unsupported_suffix_is_refused() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        parse_mod.parse_file(b"x", ".exe")


def test_cdc_change_row_is_parsed() -> None:
    event = {
        "table": "supplier_note",
        "op": "insert",
        "lsn": "0/0000001",
        "updated_at": "2025-03-14T09:00:00+00:00",
        "row": {
            "id": "DOC-000003",
            "doc_id": "DOC-000003",
            "kind": "meeting_note",
            "title": "Supplier review",
            "status": "review",
            "date": "2025-03-14",
            "keys": "sup.bpi.vendorID_0004",
            "body": "Decision: renew.",
        },
    }
    parsed = parse_mod.parse_change(event)
    assert parsed.doc_id == "DOC-000003" and parsed.kind == "meeting_note"
    assert parsed.keys == ("sup.bpi.vendorID_0004",)
    assert parsed.text == "Supplier review\nDecision: renew."


# Chunk ---------------------------------------------------------------------------------------


def test_short_text_is_one_chunk_with_its_numbers() -> None:
    chunks = chunk_text("Payment net 30 days, cap EUR 500,000.")
    assert len(chunks) == 1
    assert chunks[0].ord == 0
    assert "30" in chunks[0].numbers_sig.split() and "500,000" in chunks[0].numbers_sig.split()


def test_empty_text_has_no_chunks() -> None:
    assert chunk_text("   ") == []


def test_long_text_uses_about_400_tokens_with_15_percent_overlap() -> None:
    words = [f"word{i}" for i in range(2000)]
    text = " ".join(words)
    chunks = chunk_text(text)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk_mod._TOKEN.findall(chunk.text)) <= TARGET_TOKENS
    first, second = chunks[0].text.split(), chunks[1].text.split()
    shared = len(set(first) & set(second))
    assert 50 <= shared <= 70
    assert chunks[-1].text.split()[-1] == "word1999"
    assert [c.ord for c in chunks] == list(range(len(chunks)))


def test_table_records_become_one_chunk_each_and_skip_blanks() -> None:
    chunks = chunk_records(
        [
            "vendor_code: vendorID_0001; amount: 10.00",
            "   ",
            "vendor_code: vendorID_0002; amount: 20.00",
        ]
    )
    assert [c.text for c in chunks] == [
        "vendor_code: vendorID_0001; amount: 10.00",
        "vendor_code: vendorID_0002; amount: 20.00",
    ]
    assert [c.ord for c in chunks] == [0, 1]


def test_numbers_signature_is_sorted_and_empty_without_numbers() -> None:
    assert numbers_sig("on 2025-03-14, 30 days") == " ".join(sorted({"2025-03-14", "30"}))
    assert numbers_sig("no numbers here") == ""


# Dedup ---------------------------------------------------------------------------------------


def _base_text(seed: int, words: int = 220) -> str:
    rng = random.Random(seed)
    vocabulary = [f"term{rng.randint(0, 400)}" for _ in range(400)]
    return " ".join(rng.choice(vocabulary) for _ in range(words)) + " Payment within 30 days."


def test_exact_hash_is_sha256_of_the_bytes() -> None:
    assert exact_hash(b"abc") == hashlib.sha256(b"abc").hexdigest()


def test_near_copy_is_linked_and_hard_negative_is_not() -> None:
    base = _base_text(1)
    near = base.replace("term5 ", "term6 ", 1).replace("term7 ", "term8 ", 1)
    hard = base.replace("30 days", "60 days")
    unrelated = _base_text(2)
    groups = near_groups({"base": base, "near": near, "hard": hard, "other": unrelated})
    assert groups["base"] == groups["near"]
    assert groups["hard"] != groups["base"]
    assert groups["other"] != groups["base"]
    assert groups["base"] == "base"


def test_identical_texts_share_a_group() -> None:
    text = _base_text(3)
    groups = near_groups({"a": text, "b": text})
    assert groups["a"] == groups["b"]


def test_canonical_prefers_signed_then_earliest_then_key() -> None:
    members = [
        Member(key="c", status="draft", day="2024-01-01"),
        Member(key="b", status="signed", day="2025-06-01"),
        Member(key="a", status="approved", day="2025-01-01"),
    ]
    assert canonical_key(members) == "a"
    assert (
        canonical_key([Member("z", "signed", "2025-01-01"), Member("y", "signed", "2025-01-01")])
        == "y"
    )
    assert canonical_key([Member("x", "draft", "")]) == "x"


def test_canonical_refuses_an_empty_group() -> None:
    with pytest.raises(ValueError):
        canonical_key([])


# Link ----------------------------------------------------------------------------------------


def test_candidates_are_ontology_ids_in_order_without_trailing_dots() -> None:
    text = (
        "See sup.bpi.vendorID_0001. Then po.bpi.companyID_0000.2000000001 "
        "and inv.bpi.x_1.y, again sup.bpi.vendorID_0001."
    )
    assert candidates(text) == [
        ("supplier", "sup.bpi.vendorID_0001"),
        ("purchase_order", "po.bpi.companyID_0000.2000000001"),
        ("invoice", "inv.bpi.x_1.y"),
    ]


def test_links_are_validated_against_the_ontology_index() -> None:
    index = KeyIndex(keys=frozenset({"sup.bpi.vendorID_0001"}))
    links = link("Supplier sup.bpi.vendorID_0001 and sup.bpi.ghost_9 are named.", index)
    assert links == [
        link_mod.Link("supplier", "sup.bpi.vendorID_0001", True),
        link_mod.Link("supplier", "sup.bpi.ghost_9", False),
    ]


class _KeyCursor:
    def __init__(self, rows: dict[str, list[tuple[str]]]) -> None:
        self.rows = rows
        self.current: list[tuple[str]] = []

    def __enter__(self) -> _KeyCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: str, params: object = None) -> None:
        for table, rows in self.rows.items():
            if table in statement:
                self.current = rows
                return
        raise AssertionError(statement)

    def fetchall(self) -> list[tuple[str]]:
        return self.current


class _KeyConnection:
    def __init__(self, rows: dict[str, list[tuple[str]]]) -> None:
        self.rows = rows

    def cursor(self) -> _KeyCursor:
        return _KeyCursor(self.rows)


def test_load_index_reads_only_the_id_columns() -> None:
    connection = _KeyConnection(
        {
            "ont.supplier": [("sup.bpi.vendorID_0001",)],
            "ont.purchase_order": [("po.bpi.c.1",)],
            "ont.invoice": [("inv.bpi.1",)],
        }
    )
    index = load_index(connection)
    assert index.keys == frozenset({"sup.bpi.vendorID_0001", "po.bpi.c.1", "inv.bpi.1"})


# Embed ---------------------------------------------------------------------------------------


def test_text_hash_is_sha256_of_the_chunk_text() -> None:
    assert text_hash("chunk") == hashlib.sha256(b"chunk").hexdigest()


def test_hash_embedder_is_deterministic_normalised_and_384_wide() -> None:
    embedder = HashEmbedder()
    first, second = embedder.embed(["alpha", "beta"])
    assert len(first) == DIM == embedder.dim == 384
    assert first == embedder.embed(["alpha"])[0]
    assert first != second
    assert abs(sum(v * v for v in first) - 1.0) < 1e-9
    assert embedder.model_id == "hash-fake-384"


class _CountingEmbedder(HashEmbedder):
    def __init__(self) -> None:
        self.calls: list[int] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(len(texts))
        return super().embed(texts)


def test_rerun_embeds_nothing_and_duplicates_in_a_batch_count_once() -> None:
    embedder = _CountingEmbedder()
    cache = MemoryCache()
    first = embed_texts(["one", "two", "one"], embedder, cache)
    assert isinstance(first, EmbedResult)
    assert first.embed_calls == 2 and first.cache_hits == 0
    assert len(first.vectors) == 3 and first.vectors[0] == first.vectors[2]
    again = embed_texts(["one", "two"], embedder, cache)
    assert again.embed_calls == 0 and again.cache_hits == 2
    assert embedder.calls == [2]


def test_pg_cache_reads_and_writes_the_embedding_table() -> None:
    vector = "[" + ",".join("0.5" for _ in range(DIM)) + "]"

    class _Cursor:
        def __init__(self, log: list[tuple[str, Any]]) -> None:
            self.log = log
            self.rows: list[tuple[str, str]] = []

        def __enter__(self) -> _Cursor:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def execute(self, statement: str, params: object = None) -> None:
            self.log.append((statement, params))
            if statement.lstrip().startswith("SELECT"):
                self.rows = [("abc", vector)]

        def fetchall(self) -> list[tuple[str, str]]:
            return self.rows

    class _Conn:
        def __init__(self) -> None:
            self.log: list[tuple[str, Any]] = []
            self.commits = 0

        def cursor(self) -> _Cursor:
            return _Cursor(self.log)

        def commit(self) -> None:
            self.commits += 1

    conn = _Conn()
    cache = PgEmbeddingCache(conn)
    found = cache.get_many(["abc"], MODEL_ID)
    assert found["abc"][0] == 0.5 and len(found["abc"]) == DIM
    cache.put_many({"def": [0.25] * DIM}, MODEL_ID)
    statement, params = conn.log[-1]
    assert "ON CONFLICT" in statement and "::vector" in statement
    assert params[0] == "def" and params[1] == MODEL_ID
    assert conn.commits == 1
    assert cache.get_many([], MODEL_ID) == {}
    cache.put_many({}, MODEL_ID)
    assert conn.commits == 1


def test_snapshot_dir_follows_the_hub_cache_layout(tmp_path: Path) -> None:
    path = snapshot_dir(tmp_path)
    assert (
        path
        == tmp_path / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "snapshots" / PINNED_REVISION
    )
    assert len(PINNED_REVISION) == 40 and HF_REPO == "Qdrant/bge-small-en-v1.5-onnx-Q"


def test_download_pins_the_revision_and_returns_the_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_snapshot_download(**kwargs: Any) -> str:
        calls.append(kwargs)
        return str(snapshot_dir(Path(kwargs["cache_dir"])))

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)
    path = embed_mod.download(tmp_path)
    assert calls == [{"repo_id": HF_REPO, "revision": PINNED_REVISION, "cache_dir": str(tmp_path)}]
    assert path == snapshot_dir(tmp_path)


class _FakeModel:
    def __init__(self) -> None:
        self.batches: list[int] = []

    def embed(self, documents: list[str], batch_size: int = 256) -> Any:
        self.batches.append(len(documents))
        for _ in documents:
            yield np.full(DIM, 0.1, dtype=np.float32)


def test_fast_embedder_wraps_the_fastembed_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _FakeModel()
    seen: list[Path] = []

    def fake_create(path: Path, threads: int) -> _FakeModel:
        seen.append(path)
        return fake

    monkeypatch.setattr(embed_mod, "_create_model", fake_create)
    embedder = FastEmbedder(tmp_path)
    vectors = embedder.embed(["a", "b"])
    assert len(vectors) == 2 and len(vectors[0]) == DIM
    assert seen == [snapshot_dir(tmp_path)]
    assert embedder.embed([]) == []
    assert embedder.dim == DIM and embedder.model_id == MODEL_ID


def test_main_download_and_smoke_report_the_dimension(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KL_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(embed_mod, "download", lambda model_dir: snapshot_dir(model_dir))
    monkeypatch.setattr(embed_mod, "_create_model", lambda path, threads: _FakeModel())
    assert embed_mod.main(["--download"]) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["revision"] == PINNED_REVISION and report["model"] == MODEL_ID
    assert embed_mod.main(["--smoke", "100"]) == 0
    smoke = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert smoke["dim"] == DIM and smoke["texts"] == 100
    assert smoke["seconds_per_100"] >= 0


def test_main_without_arguments_asks_for_an_action(capsys: pytest.CaptureFixture[str]) -> None:
    assert embed_mod.main([]) == 2
    assert "--download" in capsys.readouterr().err
