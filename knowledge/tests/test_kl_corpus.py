"""Task 8.2: the seeded synthetic corpus and its 55 questions (PHASE_8_PLAN D1).

Offline: the ontology snapshot is built in memory, so no database is needed. Every test writes its
corpus into a pytest temporary directory.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_knowledge.auth import load_users
from ct_knowledge.corpus import generate, questions
from ct_knowledge.corpus.generate import (
    DEFAULT_DOCS,
    InvoiceRow,
    PurchaseOrderRow,
    Snapshot,
    SupplierRow,
    build_corpus,
    plan_quotas,
    read_snapshot,
)

N_DOCS = 400
# Five suppliers of the synthetic snapshot that hold invoices (index % 3 == 0 in _snapshot), so the
# on-hold questions have a real answer to check. The production default names the seeded five.
HOLD_VENDORS = (
    "vendorID_0000",
    "vendorID_0003",
    "vendorID_0006",
    "vendorID_0009",
    "vendorID_0012",
)
BINARY_MAGIC = {"pdf": b"%PDF-1.4", "png": b"\x89PNG\r\n\x1a\n"}


def _snapshot() -> Snapshot:
    suppliers: list[SupplierRow] = []
    purchase_orders: list[PurchaseOrderRow] = []
    invoices: list[InvoiceRow] = []
    statuses = ["APPROVED", "CLOSED", "CANCELLED", "SUBMITTED"]
    for index in range(40):
        supplier_id = f"sup.bpi.vendorID_{index:04d}"
        suppliers.append(
            SupplierRow(
                id=supplier_id,
                vendor_code=f"vendorID_{index:04d}",
                name=f"vendor_{index:04d}",
                blocked=False,
                rating="B",
            )
        )
        for slot in range(4):
            purchase_orders.append(
                PurchaseOrderRow(
                    id=f"po.bpi.companyID_0000.{2000000000 + index * 10 + slot}",
                    document_no=str(2000000000 + index * 10 + slot),
                    status=statuses[(index + slot) % 4],
                    total=Decimal(1000 + index * 37 + slot * 11) + Decimal("0.50"),
                    supplier_id=supplier_id,
                )
            )
        for slot in range(5):
            on_hold = index % 3 == 0 and slot < 2
            invoices.append(
                InvoiceRow(
                    id=f"inv.bpi.{index:04d}_{slot:05d}.{slot}",
                    supplier_invoice_no=f"RE{index:03d}-{slot:04d}",
                    amount=Decimal(200 + index * 13 + slot * 7) + Decimal("0.25"),
                    status="SUBMITTED" if on_hold else "PAID",
                    on_hold=on_hold,
                    hold_comment="price mismatch" if on_hold else None,
                    supplier_id=supplier_id,
                    outstanding=Decimal(100 + index + slot) if slot % 2 == 0 else Decimal("0"),
                )
            )
    return Snapshot(
        suppliers=tuple(suppliers),
        purchase_orders=tuple(purchase_orders),
        invoices=tuple(invoices),
    )


@pytest.fixture(scope="module")
def snapshot() -> Snapshot:
    return _snapshot()


@pytest.fixture(scope="module")
def corpus(
    tmp_path_factory: pytest.TempPathFactory, snapshot: Snapshot
) -> tuple[Path, dict[str, Any]]:
    out = tmp_path_factory.mktemp("enterprise")
    summary = build_corpus(
        out, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    return out, summary


def _questions(root: Path) -> list[dict[str, Any]]:
    lines = (root / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _acl(root: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in (root / "acl.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def _files(root: Path, pattern: str) -> Iterator[Path]:
    yield from sorted(path for path in root.glob(pattern) if path.is_file())


# Quotas -------------------------------------------------------------------------------------


def test_default_quotas_sum_to_4000_with_the_planned_source_mix() -> None:
    quotas = plan_quotas(DEFAULT_DOCS)
    assert sum(quotas.values()) == 4000
    assert quotas["pdf"] == 60
    assert quotas["png"] == 20
    assert set(quotas) == {"sharepoint", "s3", "files_eml", "files_txt", "db", "pdf", "png"}


def test_scaled_quotas_keep_the_total_and_every_source() -> None:
    quotas = plan_quotas(N_DOCS)
    assert sum(quotas.values()) == N_DOCS
    assert all(count >= 1 for count in quotas.values())


def test_plan_quotas_rejects_an_empty_corpus() -> None:
    with pytest.raises(ValueError):
        plan_quotas(0)


# Layout and sources --------------------------------------------------------------------------


def test_every_source_type_is_written(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, summary = corpus
    assert summary["documents"] == N_DOCS
    delta = json.loads((root / "sharepoint/delta/page-0001.json").read_text(encoding="utf-8"))
    assert isinstance(delta["value"], list) and delta["value"]
    assert "@odata.nextLink" in delta or "@odata.deltaLink" in delta
    pages = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((root / "sharepoint/delta").glob("*.json"))
    ]
    assert sum(1 for page in pages if "@odata.deltaLink" in page) == 1
    assert pages[-1].get("@odata.deltaLink")
    assert list(_files(root, "s3/*/*.md"))
    assert list(_files(root, "files/txt/*.txt"))
    assert list(_files(root, "files/eml/*.eml"))
    assert len(list(_files(root, "docs/*.pdf"))) == summary["by_source"]["pdf"]
    assert len(list(_files(root, "docs/*.png"))) == summary["by_source"]["png"]
    assert (
        (root / "tables/supplier_scorecard.csv")
        .read_text(encoding="utf-8")
        .startswith("vendor_code,")
    )
    assert (root / "tables/invoice_holds.csv").is_file()
    with zipfile.ZipFile(root / "tables/po_summary.xlsx") as archive:
        assert "xl/workbook.xml" in archive.namelist()
    changes = (root / "db/changes.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(changes) == summary["by_source"]["db"]
    first = json.loads(changes[0])
    assert first["table"] == "supplier_note" and first["op"] == "insert"
    assert {"id", "doc_id", "title", "status", "body"} <= set(first["row"])


def test_binary_scans_have_their_file_signatures(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    for path in _files(root, "docs/*.pdf"):
        data = path.read_bytes()
        assert data.startswith(BINARY_MAGIC["pdf"])
        assert data.rstrip().endswith(b"%%EOF")
    for path in _files(root, "docs/*.png"):
        assert path.read_bytes().startswith(BINARY_MAGIC["png"])


def test_text_files_are_ascii_with_the_header_fields(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    for path in list(_files(root, "s3/*/*.md"))[:50] + list(_files(root, "files/txt/*.txt"))[:50]:
        text = path.read_bytes().decode("ascii")
        for field in ("Title: ", "Doc: DOC-", "Kind: ", "Status: ", "Date: ", "Keys: ", "Body:\n"):
            assert field in text, (path, field)


def test_acl_sidecar_has_one_row_per_location_with_principals(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, summary = corpus
    rows = _acl(root)
    assert len(rows) == summary["locations"]
    systems = {row["source_system"] for row in rows}
    assert systems == {"sharepoint", "s3", "local_files", "documents", "tabular", "postgres_cdc"}
    for row in rows:
        assert set(row) == {"source_system", "source_uri", "principals"}
        assert row["principals"], row
        assert all(p.split(":", 1)[0] in {"group", "role"} for p in row["principals"])


def test_sharepoint_items_and_cdc_rows_match_the_sidecar(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, _ = corpus
    rows = {row["source_uri"] for row in _acl(root)}
    for page in sorted((root / "sharepoint/delta").glob("*.json")):
        for item in json.loads(page.read_text(encoding="utf-8"))["value"]:
            assert f"sharepoint/{item['id']}" in rows
            assert item["permissions"] and item["permissions"][0]["principal"]
    for line in (root / "db/changes.jsonl").read_text(encoding="utf-8").splitlines():
        assert f"supplier_note/{json.loads(line)['row']['id']}" in rows


def test_exact_near_and_hard_negative_copies_are_counted(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, summary = corpus
    assert summary["exact_copies"] == round(0.30 * N_DOCS)
    assert summary["near_copies"] == round(0.15 * N_DOCS)
    assert summary["hard_negatives"] == round(200 * N_DOCS / DEFAULT_DOCS)
    text_files = (
        list(_files(root, "sharepoint/tree/*/*.md"))
        + list(_files(root, "s3/*/*.md"))
        + list(_files(root, "files/txt/*.txt"))
    )
    hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in text_files]
    duplicates = len(hashes) - len(set(hashes))
    assert duplicates == summary["exact_copies"]


def test_hard_negatives_have_their_own_document_id(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, summary = corpus
    hard = list(_files(root, "files/txt/DOC-HN-*.txt"))
    assert len(hard) == summary["hard_negatives"]
    assert all("Doc: DOC-HN-" in path.read_text(encoding="utf-8") for path in hard)


def test_build_is_deterministic(snapshot: Snapshot, tmp_path: Path) -> None:
    first = tmp_path / "a"
    second = tmp_path / "b"
    build_corpus(
        first, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    build_corpus(
        second, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    for name in ("acl.jsonl", "questions.jsonl", "db/changes.jsonl"):
        assert (first / name).read_bytes() == (second / name).read_bytes(), name
    for path in sorted(first.glob("sharepoint/tree/*/*.md")):
        twin = second / path.relative_to(first)
        assert path.read_bytes() == twin.read_bytes()


def test_building_twice_in_one_directory_replaces_the_old_files(
    snapshot: Snapshot, tmp_path: Path
) -> None:
    build_corpus(
        tmp_path, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    stale = tmp_path / "sharepoint/tree/legal/DOC-STALE.md"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("old", encoding="utf-8")
    build_corpus(
        tmp_path, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    assert not stale.exists()


# Questions -----------------------------------------------------------------------------------


def test_fifty_five_questions_in_the_planned_categories(
    corpus: tuple[Path, dict[str, Any]],
) -> None:
    root, _ = corpus
    questions = _questions(root)
    assert len(questions) == 55
    counts: dict[str, int] = {}
    for question in questions:
        counts[question["kind"]] = counts.get(question["kind"], 0) + 1
    assert counts == {
        "unstructured": 20,
        "lookup": 10,
        "structured": 15,
        "graph": 5,
        "permission": 5,
    }
    assert len({question["id"] for question in questions}) == 55


def test_question_rows_have_the_jsonl_schema(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    for question in _questions(root):
        assert {"id", "question", "kind", "expected_doc_ids", "expected_value", "users"} <= set(
            question
        )
        assert set(question["users"]) == {"allowed", "denied"}
        assert question["users"]["allowed"]


def test_expected_documents_exist_in_the_corpus(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    known = {doc_id for row in _acl(root) for doc_id in re.findall(r"DOC-\d{6}", row["source_uri"])}
    for question in _questions(root):
        for doc_id in question["expected_doc_ids"]:
            assert doc_id in known, (question["id"], doc_id)
        if question["kind"] == "structured":
            assert question["expected_doc_ids"] == []


def test_structured_values_equal_direct_sums_of_the_snapshot(
    corpus: tuple[Path, dict[str, Any]], snapshot: Snapshot
) -> None:
    root, _ = corpus
    structured = [q for q in _questions(root) if q["kind"] == "structured"]
    assert structured
    for question in structured:
        if "invoices on hold" in question["question"]:
            vendor = next(code for code in HOLD_VENDORS if code in question["question"])
            held = [
                i.amount for i in snapshot.invoices if i.supplier_id.endswith(vendor) and i.on_hold
            ]
            assert held, "the question needs held invoices in the snapshot"
            assert Decimal(question["expected_value"]) == sum(held, Decimal("0"))
            assert question["expected_fact"] == f"on_hold_invoices={len(held)}"
        elif "open invoice value" in question["question"]:
            vendor = next(
                code
                for code in (s.vendor_code for s in snapshot.suppliers)
                if code in question["question"]
            )
            open_items = [
                i.outstanding
                for i in snapshot.invoices
                if i.supplier_id.endswith(vendor) and i.outstanding > 0 and i.status != "CANCELLED"
            ]
            assert open_items, "the question needs open invoices in the snapshot"
            assert Decimal(question["expected_value"]) == sum(open_items, Decimal("0"))
            assert question["expected_fact"] == f"open_invoices={len(open_items)}"
        else:
            vendor = next(
                code
                for code in (s.vendor_code for s in snapshot.suppliers)
                if code in question["question"]
            )
            open_total = sum(
                (
                    p.total
                    for p in snapshot.purchase_orders
                    if p.supplier_id.endswith(vendor) and p.status not in {"CLOSED", "CANCELLED"}
                ),
                Decimal("0"),
            )
            assert Decimal(question["expected_value"]) == open_total


def test_permission_questions_split_the_users_by_group(corpus: tuple[Path, dict[str, Any]]) -> None:
    root, _ = corpus
    permission = [q for q in _questions(root) if q["kind"] == "permission"]
    assert len(permission) == 5
    for question in permission:
        assert question["users"]["allowed"] == ["ct-analyst"]
        assert "ct-buyer" in question["users"]["denied"]
        assert "ct-nobody" in question["users"]["denied"]


def test_questions_are_deterministic_across_builds(
    corpus: tuple[Path, dict[str, Any]], snapshot: Snapshot, tmp_path: Path
) -> None:
    root, _ = corpus
    build_corpus(
        tmp_path, snapshot, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
    )
    assert (root / "questions.jsonl").read_bytes() == (tmp_path / "questions.jsonl").read_bytes()


def test_build_refuses_a_snapshot_without_suppliers(tmp_path: Path) -> None:
    empty = Snapshot(suppliers=(), purchase_orders=(), invoices=())
    with pytest.raises(ValueError, match="no suppliers"):
        build_corpus(
            tmp_path, empty, n_docs=N_DOCS, seed=7, users=load_users(), hold_vendors=HOLD_VENDORS
        )


# Reading the ontology (read-only) -------------------------------------------------------------


class _FakeCursor:
    def __init__(self, answers: dict[str, list[tuple[Any, ...]]]) -> None:
        self.answers = answers
        self.current: list[tuple[Any, ...]] = []
        self.statements: list[str] = []

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: str, params: object = None) -> None:
        self.statements.append(statement)
        for marker, rows in self.answers.items():
            if marker in statement:
                self.current = rows
                return
        raise AssertionError(f"unexpected statement: {statement}")

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.current


class _FakeConnection:
    def __init__(self, answers: dict[str, list[tuple[Any, ...]]]) -> None:
        self.answers = answers
        self.cursors: list[_FakeCursor] = []

    def cursor(self) -> _FakeCursor:
        cursor = _FakeCursor(self.answers)
        self.cursors.append(cursor)
        return cursor


def test_read_snapshot_samples_suppliers_and_keeps_the_holds() -> None:
    suppliers = [
        ("sup.bpi.v1", "v1", "vendor 1", False, "A"),
        ("sup.bpi.v2", "v2", "vendor 2", False, "B"),
    ]
    connection = _FakeConnection(
        {
            "FROM ont.supplier ORDER BY": suppliers,
            "WHERE on_hold": [("sup.bpi.v2",)],
            "FROM ont.purchase_order": [
                ("po.bpi.c.1", "2000000001", "APPROVED", Decimal("10.00"), "sup.bpi.v1")
            ],
            "FROM ont.invoice": [
                (
                    "inv.bpi.1",
                    "RE-1",
                    Decimal("5.00"),
                    "SUBMITTED",
                    True,
                    "late",
                    "sup.bpi.v2",
                    Decimal("5.00"),
                )
            ],
        }
    )
    snap = read_snapshot(connection, supplier_count=1, seed=7)
    assert [s.id for s in snap.suppliers] == ["sup.bpi.v2"]
    assert snap.invoices[0].on_hold and snap.invoices[0].hold_comment == "late"
    assert snap.invoices[0].outstanding == Decimal("5.00")
    assert snap.purchase_orders[0].total == Decimal("10.00")
    for cursor in connection.cursors:
        for statement in cursor.statements:
            assert statement.lstrip().upper().startswith("SELECT"), statement


def test_main_writes_the_corpus_from_the_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, snapshot: Snapshot
) -> None:
    class _Conn:
        read_only = False

        def close(self) -> None:
            return None

    monkeypatch.setattr(generate, "_connect", lambda: _Conn())
    monkeypatch.setattr(generate, "read_snapshot", lambda conn, **kwargs: snapshot)
    # The seeded five are not in the synthetic snapshot; the default names them, so swap them.
    monkeypatch.setattr(questions, "SEEDED_HOLD_VENDORS", HOLD_VENDORS)
    code = generate.main(["--out", str(tmp_path), "--docs", str(N_DOCS)])
    assert code == 0
    assert (tmp_path / "questions.jsonl").is_file()


def test_snapshot_fixture_is_consistent(snapshot: Snapshot) -> None:
    assert len(snapshot.suppliers) == 40
    assert all(isinstance(i.amount, Decimal) for i in snapshot.invoices)
    assert sum(1 for i in snapshot.invoices if i.on_hold) > 0


# The generated dataset on disk (make kl-corpus writes it) must be the current question set, so the
# eval and the benchmark read the on-hold questions too. It is not tracked in git, so this reads the
# local copy; it skips when the corpus has not been generated yet.

COMMITTED_ROOT = Path(__file__).resolve().parents[2] / "data" / "raw" / "enterprise"


def test_the_generated_dataset_on_disk_has_the_current_55_questions() -> None:
    path = COMMITTED_ROOT / "questions.jsonl"
    if not path.is_file():
        pytest.skip("the corpus is not generated here (make kl-corpus)")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 55, "run make kl-corpus: the on-disk questions are the old set"
    assert len({row["id"] for row in rows}) == 55
    on_hold = [row for row in rows if "invoices on hold" in row["question"]]
    assert len(on_hold) == len(questions.SEEDED_HOLD_VENDORS) == 5
    for vendor in questions.SEEDED_HOLD_VENDORS:
        assert any(vendor in row["question"] for row in on_hold), vendor
