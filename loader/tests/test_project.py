"""Unit tests of the projection driver (Phase 3, task 3.19; spec section 8).

No database and no docker: the SQL reads go through a fake connection that answers by the table a
statement reads, `bench` is tested with a fake subprocess, and the input file is checked by the
ERPNext reader (erpnext/ct_hooks/ct_hooks/projection/input.py) loaded from the repository. The live
run is tests/smoke/test_projection_live.py.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import pytest

ROOT = Path(__file__).resolve().parents[2]
CT_HOOKS_ROOT = ROOT / "erpnext" / "ct_hooks"
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection.input import (  # noqa: E402
    GoodsReceipt,
    Invoice,
    Item,
    Meta,
    Payment,
    PurchaseOrder,
    Supplier,
    User,
    read,
)

from ct_loader import project  # noqa: E402
from ct_loader.project import (  # noqa: E402
    COMPOSE,
    Details,
    InvoiceDetail,
    PoDetail,
    PoItemDetail,
    ProjectError,
    bench,
    build_input,
    email_for,
    fetch_details,
    ingest_mapping,
    item_code,
    item_name,
    main,
)
from ct_loader.runlog import TableCounts  # noqa: E402
from ct_loader.sample import GrFact, InvFact, ItemFact, PayFact, PoFacts, PoRow  # noqa: E402
from ct_loader.settings import RuleSettings  # noqa: E402

CUTOVER = datetime(2019, 6, 1, tzinfo=UTC)
SETTINGS = RuleSettings(
    company="companyID_0000",
    cutover=CUTOVER,
    tolerance_eur=Decimal("1.00"),
    dup_amount_rel=Decimal("0.005"),
    dup_window_days=30,
    dup_trigram_min=Decimal("0.8"),
    split_window_days=7,
)
FLOW = "THREE_WAY_INV_AFTER_GR"


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# -- the scenario: one PO with receipts, invoices and payments; every decision checked by hand -----


def _scenario() -> tuple[list[PoRow], dict[str, PoFacts], Details, list[dict[str, Any]]]:
    po = PoRow(
        key="po.bpi.A",
        document_no="4500001",
        flow=FLOW,
        spend="SPEND-A",
        items=2,
        created_at=utc(2019, 3, 1, 9, 0),
    )
    facts = PoFacts(
        items=(ItemFact("poi.bpi.A.1", FLOW, 10), ItemFact("poi.bpi.A.2", FLOW, 5)),
        grs=(
            # in the window: included, quantity 10
            GrFact("gr.bpi.g1", "poi.bpi.A.1", "g1", utc(2019, 3, 8, 8), "OK", 10),
            # after the cutover: skipped
            GrFact("gr.bpi.g2", "poi.bpi.A.1", "g2", utc(2019, 7, 1, 8), "OK", 4),
        ),
        invs=(
            # after the PO: included with the PO link
            InvFact(
                "inv.bpi.v1",
                "poi.bpi.A.1",
                "v1",
                utc(2019, 3, 9, 9),
                "OK",
                "OPEN",
                Decimal("100.00"),
            ),
            # before the PO: included without the PO link (R4)
            InvFact(
                "inv.bpi.v2",
                "poi.bpi.A.1",
                "v2",
                utc(2019, 2, 28, 12),
                "OK",
                "OPEN",
                Decimal("25.00"),
            ),
            # cancelled: skipped
            InvFact(
                "inv.bpi.v3",
                "poi.bpi.A.1",
                "v3",
                utc(2019, 3, 20, 9),
                "OK",
                "CANCELLED",
                Decimal("40.00"),
            ),
        ),
        pays=(
            # pays the invoice in full: included
            PayFact(
                "pay.bpi.p1", "inv.bpi.v1", "p1", utc(2019, 3, 25, 12), "OK", Decimal("100.00")
            ),
            # nothing left to pay: skipped
            PayFact("pay.bpi.p2", "inv.bpi.v1", "p2", utc(2019, 3, 26, 12), "OK", Decimal("5.00")),
        ),
    )
    details = Details(
        pos={"po.bpi.A": PoDetail(Decimal("150.00"), "sup.bpi.1", "emp.bpi.u1")},
        items={
            "poi.bpi.A.1": PoItemDetail(
                "po.bpi.A", "mat.bpi.m1", 10, Decimal("100.00"), Decimal("10.00"), date(2019, 3, 10)
            ),
            "poi.bpi.A.2": PoItemDetail("po.bpi.A", None, 5, Decimal("50.00"), None, None),
        },
        materials={"mat.bpi.m1": "Steel pipe"},
        suppliers={"sup.bpi.1": ("V-0001", "Supplier One BV")},
        employees={"emp.bpi.u1": "u1", "emp.bpi.u2": "U.2 X"},
        performed_by={
            "gr.bpi.g1": "emp.bpi.u2",
            "gr.bpi.g2": "emp.bpi.u2",
            "inv.bpi.v1": "emp.bpi.u2",
            "inv.bpi.v2": "emp.bpi.u2",
            "inv.bpi.v3": "emp.bpi.u2",
            "pay.bpi.p1": "emp.bpi.u2",
            "pay.bpi.p2": "emp.bpi.u2",
        },
        invoices={
            "inv.bpi.v1": InvoiceDetail("sup.bpi.1", "BN-1", date(2019, 4, 8), False, None),
            "inv.bpi.v2": InvoiceDetail("sup.bpi.1", None, None, True, "Check"),
            "inv.bpi.v3": InvoiceDetail("sup.bpi.1", "BN-3", None, False, None),
        },
    )
    manifest = [
        {
            "po": "po.bpi.A",
            "expected": {"gr": 1, "inv_po": 1, "inv_no_po": 1, "pay": 1},
            "skipped": {
                "gr": {"after_cutover": 1},
                "inv": {"cancelled": 1},
                "pay": {"overpaid": 1},
            },
        }
    ]
    return [po], {"po.bpi.A": facts}, details, manifest


def _write_sample(
    folder: Path, manifest: Sequence[Mapping[str, Any]], *, sidecar: str | None = None
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    body = "".join(
        json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n" for line in manifest
    )
    data = body.encode("ascii")
    sample = folder / "sample.jsonl"
    sample.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    (folder / "sample.sha256").write_text(f"{sidecar or digest}  sample.jsonl\n", encoding="utf-8")
    return sample


def _patch_sources(
    monkeypatch: pytest.MonkeyPatch,
    pos: list[PoRow],
    facts: dict[str, PoFacts],
    details: Details,
) -> list[frozenset[str]]:
    """Patch the database reads; the returned list records the `forced` keys population got."""
    seen: list[frozenset[str]] = []

    def population(
        conn: object, settings: object, forced: frozenset[str] = frozenset()
    ) -> list[PoRow]:
        seen.append(forced)
        return pos

    monkeypatch.setattr(project.sample, "population", population)
    monkeypatch.setattr(project.sample, "load_facts", lambda conn, rows: facts)
    monkeypatch.setattr(project, "fetch_details", lambda conn, keys: details)
    return seen


def _build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **changes: Any) -> dict[str, int]:
    pos, facts, details, manifest = _scenario()
    manifest_lines = changes.pop("manifest", manifest)
    details = changes.pop("details", details)
    facts_map = changes.pop("facts", facts)
    _patch_sources(monkeypatch, pos, facts_map, details)
    sample = _write_sample(tmp_path / "work", manifest_lines, sidecar=changes.pop("sidecar", None))
    return build_input(
        FakeConn(),  # type: ignore[arg-type]
        sample=sample,
        settings=SETTINGS,
        load_id="project-test",
        out=tmp_path / "work" / "input.jsonl",
    )


# -- the input file --------------------------------------------------------------------------------


def test_build_input_counts_equal_the_manifest_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = _build(tmp_path, monkeypatch)
    assert counts == {
        "po": 1,
        "gr": 1,
        "inv": 2,
        "pay": 1,
        "user": 2,
        "supplier": 1,
        "item": 2,
        "skipped.gr.after_cutover": 1,
        "skipped.inv.cancelled": 1,
        "skipped.pay.overpaid": 1,
    }


def test_build_input_file_is_read_by_the_erp_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    records = list(read(tmp_path / "work" / "input.jsonl"))
    meta = records[0]
    assert isinstance(meta, Meta)
    assert meta.load_id == "project-test"
    assert meta.cutover == date(2019, 6, 1)
    assert dict(meta.counts) == {
        "po": 1,
        "gr": 1,
        "inv": 2,
        "pay": 1,
        "user": 2,
        "supplier": 1,
        "item": 2,
    }
    assert [type(r) for r in records[1:3]] == [User, User]
    assert [r.key for r in records if isinstance(r, Supplier)] == ["sup.bpi.1"]
    assert [r.key for r in records if isinstance(r, Item)] == ["mat.bpi.m1", "mat.none"]


def test_documents_are_ordered_by_time_then_rank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    docs = [
        r
        for r in read(tmp_path / "work" / "input.jsonl")
        if isinstance(r, PurchaseOrder | GoodsReceipt | Invoice | Payment)
    ]
    assert [doc.key for doc in docs] == [
        "inv.bpi.v2",
        "po.bpi.A",
        "gr.bpi.g1",
        "inv.bpi.v1",
        "pay.bpi.p1",
    ]


def test_an_invoice_before_its_po_has_no_po_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    invoices = {r.key: r for r in read(tmp_path / "work" / "input.jsonl") if isinstance(r, Invoice)}
    assert invoices["inv.bpi.v2"].po is None
    assert invoices["inv.bpi.v2"].poi is None
    assert invoices["inv.bpi.v2"].on_hold is True
    assert invoices["inv.bpi.v2"].hold_comment == "Check"
    assert invoices["inv.bpi.v2"].bill_no == "inv.bpi.v2"  # no supplier number: the key
    assert invoices["inv.bpi.v2"].due_date == date(2019, 2, 28)  # no due date: the posting day
    assert invoices["inv.bpi.v1"].po == "po.bpi.A"
    assert invoices["inv.bpi.v1"].qty == Decimal("10")
    assert invoices["inv.bpi.v1"].rate == Decimal("10.00")
    assert invoices["inv.bpi.v2"].rate == Decimal("2.50")


def test_the_purchase_order_and_its_receipt_carry_the_item_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    records = list(read(tmp_path / "work" / "input.jsonl"))
    order = next(r for r in records if isinstance(r, PurchaseOrder))
    assert order.grand_total == Decimal("150.00")
    assert [item.key for item in order.items] == ["poi.bpi.A.1", "poi.bpi.A.2"]
    assert order.items[0].schedule_date == date(2019, 3, 10)
    assert order.items[1].item == "mat.none"
    assert order.items[1].schedule_date == date(2019, 3, 1)  # no promised date: the PO date
    receipt = next(r for r in records if isinstance(r, GoodsReceipt))
    assert (receipt.qty, receipt.rate, receipt.poi) == (
        Decimal("10"),
        Decimal("10.00"),
        "poi.bpi.A.1",
    )
    payment = next(r for r in records if isinstance(r, Payment))
    assert payment.amount == Decimal("100.00")
    assert payment.inv == "inv.bpi.v1"


def test_the_items_are_named_from_the_material_and_the_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    items = {r.key: r for r in read(tmp_path / "work" / "input.jsonl") if isinstance(r, Item)}
    assert items["mat.bpi.m1"].name == "Steel pipe"
    assert items["mat.bpi.m1"].code == item_code("mat.bpi.m1")
    assert items["mat.none"].code == "MAT-UNSPECIFIED"
    assert items["mat.none"].name == "Unspecified material"


def test_the_users_are_named_by_their_user_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    users = {r.key: r for r in read(tmp_path / "work" / "input.jsonl") if isinstance(r, User)}
    assert users["emp.bpi.u1"].email == "u1@bpi.example"
    assert users["emp.bpi.u2"].email == "u.2-x@bpi.example"


def test_the_input_sidecar_holds_the_file_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _build(tmp_path, monkeypatch)
    data = (tmp_path / "work" / "input.jsonl").read_bytes()
    sidecar = (tmp_path / "work" / "input.sha256").read_text(encoding="utf-8")
    assert sidecar == f"{hashlib.sha256(data).hexdigest()}  input.jsonl\n"


def test_a_manifest_that_disagrees_exits_with_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, manifest = _scenario()
    wrong = [{**manifest[0], "expected": {"gr": 2, "inv_po": 1, "inv_no_po": 1, "pay": 1}}]
    with pytest.raises(ProjectError) as caught:
        _build(tmp_path, monkeypatch, manifest=wrong)
    assert caught.value.exit_code == 4
    assert not (tmp_path / "work" / "input.jsonl").exists()


def test_a_skip_reason_that_disagrees_exits_with_4(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, manifest = _scenario()
    wrong = [{**manifest[0], "skipped": {"gr": {}, "inv": {}, "pay": {}}}]
    with pytest.raises(ProjectError) as caught:
        _build(tmp_path, monkeypatch, manifest=wrong)
    assert caught.value.exit_code == 4


def test_a_sample_whose_sha256_does_not_match_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ProjectError, match="sha256"):
        _build(tmp_path, monkeypatch, sidecar="0" * 64)


def test_a_missing_sample_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ProjectError, match="missing"):
        build_input(
            FakeConn(),  # type: ignore[arg-type]
            sample=tmp_path / "absent.jsonl",
            settings=SETTINGS,
            load_id="x",
            out=tmp_path / "input.jsonl",
        )


def test_the_population_is_read_with_the_sample_pos_forced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planted POs of the second company are in the sample (ADR-17 item 2): the population
    read must include them, as the sampler's own read did."""
    pos, facts, details, manifest = _scenario()
    seen = _patch_sources(monkeypatch, pos, facts, details)
    sample = _write_sample(tmp_path / "work", manifest)
    build_input(
        FakeConn(),  # type: ignore[arg-type]
        sample=sample,
        settings=SETTINGS,
        load_id="project-test",
        out=tmp_path / "work" / "input.jsonl",
    )
    assert seen == [frozenset(row["po"] for row in manifest)]


def test_a_sample_po_outside_the_population_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, facts, details, manifest = _scenario()
    _patch_sources(monkeypatch, [], facts, details)
    sample = _write_sample(tmp_path / "work", manifest)
    with pytest.raises(ProjectError, match="outside the population") as caught:
        build_input(
            FakeConn(),  # type: ignore[arg-type]
            sample=sample,
            settings=SETTINGS,
            load_id="x",
            out=tmp_path / "work" / "input.jsonl",
        )
    assert caught.value.exit_code == 2


def test_an_employee_missing_from_the_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    broken = replace(details, employees={})
    with pytest.raises(ProjectError, match=r"emp\.bpi\.u1"):
        _build(tmp_path, monkeypatch, details=broken)


def test_two_employees_with_one_email_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    clash = replace(details, employees={"emp.bpi.u1": "A B", "emp.bpi.u2": "a-b"})
    with pytest.raises(ProjectError, match="same email"):
        _build(tmp_path, monkeypatch, details=clash)


def test_a_receipt_without_a_performer_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    missing = replace(
        details, performed_by={k: v for k, v in details.performed_by.items() if k != "gr.bpi.g1"}
    )
    with pytest.raises(ProjectError, match=r"gr\.bpi\.g1"):
        _build(tmp_path, monkeypatch, details=missing)


def test_a_purchase_order_without_a_creator_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    orphan = replace(details, pos={"po.bpi.A": PoDetail(Decimal("150.00"), "sup.bpi.1", None)})
    with pytest.raises(ProjectError, match="no creator"):
        _build(tmp_path, monkeypatch, details=orphan)


def test_a_material_missing_from_the_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    gone = replace(details, materials={})
    with pytest.raises(ProjectError, match=r"mat\.bpi\.m1"):
        _build(tmp_path, monkeypatch, details=gone)


def test_a_supplier_missing_from_the_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    gone = replace(details, suppliers={})
    with pytest.raises(ProjectError, match=r"sup\.bpi\.1"):
        _build(tmp_path, monkeypatch, details=gone)


def test_an_invoice_without_a_detail_row_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, details, _ = _scenario()
    gone = replace(details, invoices={})
    # The invoices are decided in posting order, so the R4 invoice inv.bpi.v2 comes first.
    with pytest.raises(ProjectError, match=r"inv\.bpi\.v2"):
        _build(tmp_path, monkeypatch, details=gone)


def test_item_code_and_name_follow_the_material() -> None:
    assert item_code(None) == "MAT-UNSPECIFIED"
    code = item_code("mat.bpi.m1")
    assert code.startswith("MAT-") and len(code) == len("MAT-") + 16
    assert code == code.upper()
    assert item_code("mat.bpi.m1") == code  # deterministic
    assert item_name(None) == "Unspecified material"
    assert item_name("   ") == "Unspecified material"
    assert item_name("x" * 200) == "x" * 140
    assert item_name("Steel pipe") == "Steel pipe"


def test_email_for_lower_cases_and_replaces_unsafe_characters() -> None:
    assert email_for("u1") == "u1@bpi.example"
    assert email_for("U.2 X") == "u.2-x@bpi.example"
    assert email_for("A_B/c") == "a_b-c@bpi.example"


# -- fake connection that answers by the table a statement reads -----------------------------------


class FakeCopy:
    def __init__(self, sink: list[tuple[object, ...]]) -> None:
        self._sink = sink

    def __enter__(self) -> FakeCopy:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def write_row(self, row: tuple[object, ...]) -> None:
        self._sink.append(tuple(row))


class FakeCursor:
    """Answers each statement from a route table; records the SQL. UPDATE rowcount = rows copied."""

    def __init__(
        self, routes: Callable[[str, Any], tuple[list[tuple[Any, ...]], list[str] | None]]
    ) -> None:
        self.routes = routes
        self.sql: list[str] = []
        self.params: list[Any] = []
        self.copied: list[tuple[object, ...]] = []
        self.copy_sql: list[str] = []
        self.rowcount = -1
        self.description: list[SimpleNamespace] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        self.sql.append(sql)
        self.params.append(params)
        if sql.startswith("CREATE TEMP TABLE"):
            self.copied = []
        rows, names = self.routes(sql, params)
        self._rows = list(rows)
        self.description = None if names is None else [SimpleNamespace(name=n) for n in names]
        if sql.startswith("UPDATE ont."):
            self.rowcount = len(self.copied)
        elif sql.startswith(("INSERT INTO ops.load_run", "UPDATE ops.load_run")) or sql.startswith(
            "INSERT INTO ont.external_id"
        ):
            self.rowcount = 1
        else:
            self.rowcount = len(self._rows) if names is not None else -1
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def copy(self, sql: str) -> FakeCopy:
        self.copy_sql.append(sql)
        return FakeCopy(self.copied)


class FakeConn:
    def __init__(
        self,
        routes: Callable[[str, Any], tuple[list[tuple[Any, ...]], list[str] | None]] | None = None,
    ) -> None:
        self.cur = FakeCursor(routes or (lambda sql, params: ([], None)))
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return self.cur

    def execute(self, sql: str, params: Any = None) -> FakeCursor:
        return self.cur.execute(sql, params)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        return None


# -- fetch_details ---------------------------------------------------------------------------------

PO_COLUMNS = ["id", "grand_total_eur", "supplier_id", "created_by_id"]


def _detail_routes(sql: str, params: Any) -> tuple[list[tuple[Any, ...]], list[str] | None]:
    if "FROM ont.purchase_order AS po" in sql:
        return [("po.bpi.A", Decimal("150.00"), "sup.bpi.1", "emp.bpi.u1")], None
    if "FROM ont.po_item AS i" in sql:
        return [
            (
                "poi.bpi.A.1",
                "po.bpi.A",
                "mat.bpi.m1",
                10,
                Decimal("100.00"),
                Decimal("10.00"),
                date(2019, 3, 10),
            ),
            ("poi.bpi.A.2", "po.bpi.A", None, 5, Decimal("50.00"), None, None),
        ], None
    if "FROM ont.material AS m" in sql:
        return [("mat.bpi.m1", "Steel pipe")], None
    if "FROM ont.supplier AS s" in sql:
        return [("sup.bpi.1", "V-0001", "Supplier One BV")], None
    if "FROM ont.employee AS e" in sql:
        return [("emp.bpi.u1", "u1"), ("emp.bpi.u2", "U.2 X")], None
    if "FROM ont.goods_receipt AS g" in sql:
        return [("gr.bpi.g1", "emp.bpi.u2")], None
    if "FROM ont.invoice AS v" in sql:
        return [
            ("inv.bpi.v1", "emp.bpi.u2", "sup.bpi.1", "BN-1", date(2019, 4, 8), False, None)
        ], None
    if "FROM ont.payment AS p" in sql:
        return [("pay.bpi.p1", "emp.bpi.u2")], None
    raise AssertionError(f"unexpected statement: {sql[:80]}")


def test_fetch_details_reads_each_directory_once_and_keys_them_by_id() -> None:
    conn = FakeConn(_detail_routes)
    details = fetch_details(conn, ["po.bpi.A"])  # type: ignore[arg-type]
    assert details.pos["po.bpi.A"] == PoDetail(Decimal("150.00"), "sup.bpi.1", "emp.bpi.u1")
    assert details.items["poi.bpi.A.1"].material_id == "mat.bpi.m1"
    assert details.items["poi.bpi.A.2"].material_id is None
    assert details.materials == {"mat.bpi.m1": "Steel pipe"}
    assert details.suppliers == {"sup.bpi.1": ("V-0001", "Supplier One BV")}
    assert details.employees == {"emp.bpi.u1": "u1", "emp.bpi.u2": "U.2 X"}
    assert details.performed_by == {
        "gr.bpi.g1": "emp.bpi.u2",
        "inv.bpi.v1": "emp.bpi.u2",
        "pay.bpi.p1": "emp.bpi.u2",
    }
    assert details.invoices["inv.bpi.v1"] == InvoiceDetail(
        "sup.bpi.1", "BN-1", date(2019, 4, 8), False, None
    )


# -- ingest_mapping --------------------------------------------------------------------------------

ORDER_COLUMNS = [
    "id",
    "document_no",
    "company",
    "doc_type",
    "status",
    "grand_total_eur",
    "requested_by_id",
    "erp_name",
    "order_date",
]
RECEIPT_COLUMNS = [
    "id",
    "posted_at",
    "quantity",
    "value_eur",
    "erp_name",
    "condition",
    "po_item_id",
]
INVOICE_COLUMNS = [
    "id",
    "erp_name",
    "supplier_invoice_no",
    "amount_eur",
    "outstanding_eur",
    "status",
    "is_return",
    "on_hold",
    "hold_comment",
    "posted_at",
    "due_date",
    "po_item_id",
    "supplier_id",
]


BASE_COLUMNS: Final[tuple[str, ...]] = ("org_id", "_src_system", "_src_record_id")


def _base(object_id: str) -> tuple[str, str, str]:
    return ("org.bpi", "bpi", object_id)


def _ingest_routes(
    existing: Sequence[tuple[str, str, str]] = (),
    order_rows: Sequence[tuple[Any, ...]] = (),
    receipt_rows: Sequence[tuple[Any, ...]] = (),
    invoice_rows: Sequence[tuple[Any, ...]] = (),
) -> Callable[[str, Any], tuple[list[tuple[Any, ...]], list[str] | None]]:
    tables = {
        "purchase_order": (ORDER_COLUMNS, list(order_rows)),
        "goods_receipt": (RECEIPT_COLUMNS, list(receipt_rows)),
        "invoice": (INVOICE_COLUMNS, list(invoice_rows)),
    }

    def route(sql: str, params: Any) -> tuple[list[tuple[Any, ...]], list[str] | None]:
        if "FROM ont.external_id WHERE system" in sql:
            return list(existing), None
        for table, (columns, rows) in tables.items():
            if f"SELECT * FROM ont.{table} WHERE id = ANY" in sql:  # noqa: S608
                # SELECT * also returns the base columns (the hash needs them).
                wanted = set(params["ids"])
                kept = [(*row, *_base(row[0])) for row in rows if row[0] in wanted]
                return kept, [*columns, *BASE_COLUMNS]
        return [], None

    return route


def _order_row(order_id: str, erp_name: str | None = None) -> tuple[Any, ...]:
    return (
        order_id,
        "4500001",
        "companyID_0000",
        "STANDARD",
        "APPROVED",
        Decimal("150.00"),
        None,
        erp_name,
        date(2019, 3, 1),
    )


def _mapping_file(tmp_path: Path, lines: Iterable[Mapping[str, str]]) -> Path:
    path = tmp_path / "mapping.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


LOADED_AT = utc(2019, 1, 1, 0)
FOUR = [
    {"key": "po.bpi.A", "doctype": "Purchase Order", "name": "PO-0001"},
    {"key": "gr.bpi.g1", "doctype": "Purchase Receipt", "name": "PR-0001"},
    {"key": "inv.bpi.v1", "doctype": "Purchase Invoice", "name": "PI-0001"},
    {"key": "pay.bpi.p1", "doctype": "Payment Entry", "name": "PE-0001"},
]


def test_ingest_writes_external_ids_and_erp_names(tmp_path: Path) -> None:
    conn = FakeConn(
        _ingest_routes(
            order_rows=[_order_row("po.bpi.A")],
            receipt_rows=[
                ("gr.bpi.g1", utc(2019, 3, 8), 10, Decimal("100"), None, None, "poi.bpi.A.1")
            ],
            invoice_rows=[
                (
                    "inv.bpi.v1",
                    None,
                    "BN-1",
                    Decimal("100"),
                    Decimal("0"),
                    "PAID",
                    False,
                    False,
                    None,
                    utc(2019, 3, 9),
                    date(2019, 4, 8),
                    "poi.bpi.A.1",
                    "sup.bpi.1",
                )
            ],
        )
    )
    counts = ingest_mapping(
        conn,  # type: ignore[arg-type]
        mapping=_mapping_file(tmp_path, FOUR),
        load_id="project-test",
        loaded_at=LOADED_AT,
    )
    assert counts["ont.external_id"] == TableCounts(inserted=4, updated=0, unchanged=0)
    assert counts["ont.purchase_order"].updated == 1
    assert counts["ont.goods_receipt"].updated == 1
    assert counts["ont.invoice"].updated == 1
    assert conn.commits == 1
    assert conn.rollbacks == 0
    external = [s for s in conn.cur.sql if s.startswith("INSERT INTO ont.external_id")]
    assert len(external) == 4
    assert any(s.startswith("INSERT INTO ops.load_run") for s in conn.cur.sql)
    assert any(s.startswith("UPDATE ops.load_run") for s in conn.cur.sql)


def test_ingest_records_each_external_id_with_its_table_and_doctype(tmp_path: Path) -> None:
    conn = FakeConn(_ingest_routes())
    ingest_mapping(
        conn, mapping=_mapping_file(tmp_path, FOUR), load_id="project-test", loaded_at=LOADED_AT
    )  # type: ignore[arg-type]
    inserts = [
        params
        for sql, params in zip(conn.cur.sql, conn.cur.params, strict=True)
        if sql.startswith("INSERT INTO ont.external_id")
    ]
    assert inserts[0] == {
        "key": "po.bpi.A",
        "table": "purchase_order",
        "doctype": "Purchase Order",
        "name": "PO-0001",
        "load_id": "project-test",
        "loaded_at": LOADED_AT,
    }
    assert [row["table"] for row in inserts] == [
        "purchase_order",
        "goods_receipt",
        "invoice",
        "payment",
    ]


def test_ingest_keeps_a_mapping_that_is_already_recorded(tmp_path: Path) -> None:
    existing = [
        ("po.bpi.A", "purchase_order", "Purchase Order", "PO-0001"),
        ("gr.bpi.g1", "goods_receipt", "Purchase Receipt", "PR-0001"),
        ("inv.bpi.v1", "invoice", "Purchase Invoice", "PI-0001"),
        ("pay.bpi.p1", "payment", "Payment Entry", "PE-0001"),
    ]
    conn = FakeConn(_ingest_routes(existing=[(k, d, n) for k, _, d, n in existing]))
    counts = ingest_mapping(
        conn,  # type: ignore[arg-type]
        mapping=_mapping_file(tmp_path, FOUR),
        load_id="project-test",
        loaded_at=LOADED_AT,
    )
    assert counts["ont.external_id"] == TableCounts(inserted=0, updated=0, unchanged=4)
    assert not [s for s in conn.cur.sql if s.startswith("INSERT INTO ont.external_id")]


def test_ingest_refuses_a_key_mapped_to_another_name(tmp_path: Path) -> None:
    conn = FakeConn(_ingest_routes(existing=[("po.bpi.A", "Purchase Order", "PO-OLD")]))
    with pytest.raises(ProjectError, match="another name") as caught:
        ingest_mapping(
            conn,  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, FOUR),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )
    assert caught.value.exit_code == 4
    assert conn.rollbacks == 1
    assert conn.commits == 0


def test_ingest_refuses_a_name_mapped_to_two_keys(tmp_path: Path) -> None:
    lines = [
        {"key": "po.bpi.A", "doctype": "Purchase Order", "name": "PO-0001"},
        {"key": "po.bpi.B", "doctype": "Purchase Order", "name": "PO-0001"},
    ]
    with pytest.raises(ProjectError, match="another key") as caught:
        ingest_mapping(
            FakeConn(_ingest_routes()),  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, lines),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )
    assert caught.value.exit_code == 4


def test_ingest_refuses_a_name_recorded_for_another_key(tmp_path: Path) -> None:
    conn = FakeConn(_ingest_routes(existing=[("po.bpi.B", "Purchase Order", "PO-0001")]))
    with pytest.raises(ProjectError, match="another key") as caught:
        ingest_mapping(
            conn,  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, FOUR[:1]),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )
    assert caught.value.exit_code == 4


def test_ingest_refuses_an_erp_name_already_set_to_another(tmp_path: Path) -> None:
    conn = FakeConn(_ingest_routes(order_rows=[_order_row("po.bpi.A", erp_name="PO-OLD")]))
    with pytest.raises(ProjectError, match="already has") as caught:
        ingest_mapping(
            conn,  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, FOUR[:1]),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )
    assert caught.value.exit_code == 4


def test_ingest_keeps_an_erp_name_that_is_already_the_same(tmp_path: Path) -> None:
    conn = FakeConn(_ingest_routes(order_rows=[_order_row("po.bpi.A", erp_name="PO-0001")]))
    counts = ingest_mapping(
        conn,  # type: ignore[arg-type]
        mapping=_mapping_file(tmp_path, FOUR[:1]),
        load_id="project-test",
        loaded_at=LOADED_AT,
    )
    assert counts["ont.purchase_order"] == TableCounts(inserted=0, updated=0, unchanged=1)


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ({"key": "po.bpi.A", "doctype": "Payment Entry", "name": "PE-1"}, "does not match"),
        ({"key": "xx.1", "doctype": "Purchase Order", "name": "PO-1"}, "unknown key prefix"),
        ({"key": "", "doctype": "Purchase Order", "name": "PO-1"}, "must be a non-empty"),
    ],
)
def test_ingest_refuses_a_malformed_mapping_line(
    tmp_path: Path, line: dict[str, str], reason: str
) -> None:
    with pytest.raises(ProjectError, match=reason):
        ingest_mapping(
            FakeConn(_ingest_routes()),  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, [line]),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )


def test_ingest_refuses_a_duplicate_key_in_the_mapping(tmp_path: Path) -> None:
    lines = [FOUR[0], {**FOUR[0], "name": "PO-0002"}]
    with pytest.raises(ProjectError, match="twice"):
        ingest_mapping(
            FakeConn(_ingest_routes()),  # type: ignore[arg-type]
            mapping=_mapping_file(tmp_path, lines),
            load_id="project-test",
            loaded_at=LOADED_AT,
        )


def test_ingest_refuses_a_missing_mapping_file(tmp_path: Path) -> None:
    with pytest.raises(ProjectError, match="mapping"):
        ingest_mapping(
            FakeConn(_ingest_routes()),  # type: ignore[arg-type]
            mapping=tmp_path / "absent.jsonl",
            load_id="project-test",
            loaded_at=LOADED_AT,
        )


# -- bench -----------------------------------------------------------------------------------------


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def test_bench_passes_the_kwargs_as_a_python_literal(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        seen["argv"] = argv
        seen["env"] = kwargs["env"]
        return _completed(stdout="{'errors': 0}\n")

    monkeypatch.setattr(project.subprocess, "run", fake_run)
    monkeypatch.setenv("OPENFGA_STORE_ID", "store-1")
    result = bench("golden.localhost", "ct_hooks.projection.run.run", {"flag": True, "n": None})
    argv = seen["argv"]
    assert argv[: len(COMPOSE)] == list(COMPOSE)
    assert argv[len(COMPOSE) :] == [
        "exec",
        "-T",
        "backend",
        "bench",
        "--site",
        "golden.localhost",
        "execute",
        "ct_hooks.projection.run.run",
        "--kwargs",
        "{'flag': True, 'n': None}",
    ]
    assert "OPENFGA_STORE_ID" not in seen["env"]
    assert result == {"errors": 0}


def test_bench_reads_the_last_line_as_the_returned_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        project.subprocess,
        "run",
        lambda argv, **kwargs: _completed(stdout='log line\n{"created": {"Purchase Order": 2}}\n'),
    )
    assert bench("golden.localhost", "m.run", {}) == {"created": {"Purchase Order": 2}}


def test_bench_accepts_a_python_literal_dict_as_the_last_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        project.subprocess,
        "run",
        lambda argv, **kwargs: _completed(stdout="{'errors': 3}\n"),
    )
    assert bench("golden.localhost", "m.run", {}) == {"errors": 3}


def test_bench_hides_stderr_when_the_call_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        project.subprocess,
        "run",
        lambda argv, **kwargs: _completed(returncode=1, stderr="password XYZ-SECRET"),
    )
    with pytest.raises(ProjectError, match="exited 1") as caught:
        bench("golden.localhost", "m.run", {})
    assert "XYZ-SECRET" not in str(caught.value)
    assert caught.value.exit_code == 2


@pytest.mark.parametrize("stdout", ["", "   \n", "not a value at all\n", "[1, 2]\n"])
def test_bench_refuses_output_that_is_not_a_dict(
    monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    monkeypatch.setattr(project.subprocess, "run", lambda argv, **kwargs: _completed(stdout=stdout))
    with pytest.raises(ProjectError):
        bench("golden.localhost", "m.run", {})


# -- command line ----------------------------------------------------------------------------------


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(project, "INPUT_PATH", tmp_path / "input.jsonl")
    monkeypatch.setattr(project, "ERP_OUT", tmp_path / "erp-out")
    monkeypatch.setattr(project, "WORK_DIR", tmp_path)
    return tmp_path


def _meta_file(path: Path, load_id: str = "project-test") -> None:
    path.write_text(json.dumps({"t": "meta", "load_id": load_id}) + "\n", encoding="utf-8")


def test_main_runs_the_bench_stages_with_container_paths(
    paths: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _meta_file(paths / "input.jsonl")
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def fake_bench(site: str, method: str, kwargs: dict[str, Any], **_: Any) -> dict[str, Any]:
        calls.append((site, method, kwargs))
        return {"errors": 0}

    monkeypatch.setattr(project, "bench", fake_bench)
    assert main(["--stage", "masters"]) == 0
    assert main(["--stage", "transactions"]) == 0
    assert main(["--stage", "backfill"]) == 0
    assert calls == [
        (
            "golden.localhost",
            "ct_hooks.projection.masters.run",
            {"input_path": "/ct/work/projection/input.jsonl"},
        ),
        (
            "golden.localhost",
            "ct_hooks.projection.run.run",
            {"input_path": "/ct/work/projection/input.jsonl", "out_dir": "/ct/out"},
        ),
        (
            "golden.localhost",
            "ct_hooks.projection.backfill.run",
            {"input_path": "/ct/work/projection/input.jsonl", "out_dir": "/ct/out"},
        ),
    ]


def test_main_returns_the_exit_code_of_a_refusal(
    paths: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _meta_file(paths / "input.jsonl")

    def refused(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ProjectError("counts differ", exit_code=4)

    monkeypatch.setattr(project, "bench", refused)
    assert main(["--stage", "transactions"]) == 4
    assert "counts differ" in capsys.readouterr().out


def test_main_ingest_reads_the_load_id_from_the_input_file(
    paths: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _meta_file(paths / "input.jsonl", load_id="project-xyz")
    folder = paths / "erp-out" / "project-xyz"
    folder.mkdir(parents=True)
    (folder / "mapping.jsonl").write_text("", encoding="utf-8")
    seen: dict[str, Any] = {}
    conn = FakeConn(_ingest_routes())
    monkeypatch.setattr(project, "connect_loader", lambda: conn)

    def fake_ingest(
        conn_arg: Any, *, mapping: Path, load_id: str, loaded_at: datetime
    ) -> dict[str, TableCounts]:
        seen.update(mapping=mapping, load_id=load_id)
        return {"ont.external_id": TableCounts(inserted=0, updated=0, unchanged=0)}

    monkeypatch.setattr(project, "ingest_mapping", fake_ingest)
    assert main(["--stage", "ingest"]) == 0
    assert seen["load_id"] == "project-xyz"
    assert seen["mapping"] == folder / "mapping.jsonl"
    assert "ont.external_id inserted=0" in capsys.readouterr().out


def test_main_input_stage_builds_the_file_after_the_disk_check(
    paths: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[Path] = []
    monkeypatch.setattr(project, "require_free", lambda path, min_gb: checked.append(path) or 100)
    monkeypatch.setattr(project, "connect_loader", lambda: FakeConn())
    monkeypatch.setattr(project, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(project, "build_input", lambda conn, **kwargs: {"po": 1})
    assert main(["--stage", "input"]) == 0
    assert checked == [paths]


def test_main_stops_when_the_disk_is_short(
    paths: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ct_loader.diskguard import DiskError

    def short(path: Path, min_gb: int) -> int:
        raise DiskError("D: free space below 15 GB")

    monkeypatch.setattr(project, "require_free", short)
    assert main(["--stage", "all"]) == 2
    assert "free space below 15 GB" in capsys.readouterr().out


def test_main_all_runs_every_stage_in_order(paths: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(project, "require_free", lambda path, min_gb: 100)
    monkeypatch.setattr(project, "connect_loader", lambda: FakeConn())
    monkeypatch.setattr(project, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(project, "build_input", lambda conn, **kwargs: order.append("input") or {})
    _meta_file(paths / "input.jsonl")
    monkeypatch.setattr(
        project,
        "bench",
        lambda site, method, kwargs, **_: order.append(method.rsplit(".", 2)[-2]) or {},
    )
    monkeypatch.setattr(
        project,
        "ingest_mapping",
        lambda conn, **kwargs: order.append("ingest") or {},
    )
    assert main(["--stage", "all"]) == 0
    assert order == ["input", "masters", "run", "backfill", "ingest"]


def test_a_stage_is_refused_without_an_input_file(
    paths: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--stage", "masters"]) == 2
    assert "input" in capsys.readouterr().out


def test_ingest_stage_refuses_when_mapping_is_missing(
    paths: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _meta_file(paths / "input.jsonl")
    monkeypatch.setattr(project, "connect_loader", lambda: FakeConn())
    assert main(["--stage", "ingest"]) == 2
    assert "mapping" in capsys.readouterr().out


def test_the_bench_parse_error_names_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        project.subprocess, "run", lambda argv, **kwargs: _completed(stdout="{'x': }\n")
    )
    with pytest.raises(ProjectError) as caught:
        bench("golden.localhost", "m.run", {})
    assert "{'x'" not in str(caught.value)
