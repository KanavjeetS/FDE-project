"""Host tests for the transaction projection (task 3.19, spec section 8.2, run.py).

The orchestration (order, skip-if-exists, commit batches, rollback, mapping, report) is tested
against an in-memory ERPNext gateway that has commit and rollback semantics. The frappe adapter
(FrappeErp) is tested against a fake frappe module that records its calls. Both run on the host;
the live run is tests/smoke/test_projection_live.py.
"""

from __future__ import annotations

import json
import sys
import types
from collections.abc import Iterable, Mapping
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks.projection import run  # noqa: E402
from ct_hooks.projection.run import (  # noqa: E402
    FrappeErp,
    ProjectionError,
    execute,
    summarize,
)

FIXTURE = CT_HOOKS_ROOT / "tests" / "fixtures" / "input_min.jsonl"
LOAD_ID = "fixture-min"
ALL_DOCS = 8  # po x2, gr x2, inv x3, pay x1 in input_min.jsonl


class FakeErp:
    """An in-memory ERPNext gateway. Uncommitted work is visible to its own session, as in a DB."""

    def __init__(self, fail_keys: Iterable[str] = (), bad_total_keys: Iterable[str] = ()) -> None:
        self.fail_keys = set(fail_keys)
        self.bad_total_keys = set(bad_total_keys)
        self.committed: dict[str, tuple[str, str]] = {}
        self.committed_rows: dict[str, tuple[str, str]] = {}
        self.staged: dict[str, tuple[str, str]] = {}
        self.staged_rows: dict[str, tuple[str, str]] = {}
        self.calls: list[tuple[Any, ...]] = []
        self.holds: list[tuple[str, str]] = []
        self.commits = 0
        self.rollbacks = 0
        self._seq = 0

    def _name(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:04d}"

    def _check(self, key: str) -> None:
        if key in self.fail_keys:
            raise RuntimeError("simulated database error")

    def begin(self) -> None:
        self.calls.append(("begin",))

    def cash_account(self, company: str) -> str:
        assert company == "companyID_0000"
        return "Cash In Hand - C0"

    def existing(self) -> dict[tuple[str, str], str]:
        found: dict[tuple[str, str], str] = {}
        for key, (doctype, name) in {**self.committed, **self.staged}.items():
            found[(doctype, key)] = name
        return found

    def po_item_rows(self) -> dict[str, tuple[str, str]]:
        return {**self.committed_rows, **self.staged_rows}

    def insert_po(self, doc: Mapping[str, Any]) -> tuple[str, Decimal, dict[str, str]]:
        key = str(doc["ct_source_key"])
        self._check(key)
        name = self._name("PO")
        total = sum(Decimal(row["qty"]) * Decimal(row["rate"]) for row in doc["items"])  # type: ignore[index]
        if key in self.bad_total_keys:
            total += Decimal("1.00")
        rows = {str(row["ct_source_key"]): self._name("ROW") for row in doc["items"]}  # type: ignore[index]
        self.staged[key] = ("Purchase Order", name)
        for poi, row_name in rows.items():
            self.staged_rows[poi] = (name, row_name)
        self.calls.append(("po", key))
        return name, total, rows

    def insert_pr(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str:
        key = str(header["ct_source_key"])
        self._check(key)
        name = self._name("PR")
        self.staged[key] = ("Purchase Receipt", name)
        self.calls.append(("pr", po_name, row_name, dict(item)))
        return name

    def insert_pi_from_po(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str:
        key = str(header["ct_source_key"])
        self._check(key)
        name = self._name("PI")
        self.staged[key] = ("Purchase Invoice", name)
        self.calls.append(("pi_po", po_name, row_name, dict(item)))
        return name

    def insert_pi(self, doc: Mapping[str, Any]) -> str:
        key = str(doc["ct_source_key"])
        self._check(key)
        name = self._name("PI")
        self.staged[key] = ("Purchase Invoice", name)
        self.calls.append(("pi", key))
        return name

    def insert_pe(self, pi_name: str, header: Mapping[str, Any], amount: str) -> str:
        key = str(header["ct_source_key"])
        self._check(key)
        name = self._name("PE")
        self.staged[key] = ("Payment Entry", name)
        self.calls.append(("pe", pi_name, amount))
        return name

    def hold(self, name: str, comment: str) -> None:
        self.holds.append((name, comment))

    def commit(self) -> None:
        self.committed.update(self.staged)
        self.committed_rows.update(self.staged_rows)
        self.staged.clear()
        self.staged_rows.clear()
        self.commits += 1

    def rollback(self) -> None:
        self.staged.clear()
        self.staged_rows.clear()
        self.rollbacks += 1


def _mapping(out: Path) -> list[dict[str, str]]:
    path = out / LOAD_ID / "mapping.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _errors(out: Path) -> list[dict[str, str]]:
    path = out / LOAD_ID / "errors.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_projects_every_document_in_input_order(tmp_path: Path) -> None:
    erp = FakeErp()
    result = execute(erp, FIXTURE, tmp_path)
    assert result["created"] == {
        "Purchase Order": 2,
        "Purchase Receipt": 2,
        "Purchase Invoice": 3,
        "Payment Entry": 1,
    }
    assert result["existing"] == {}
    assert result["errors"] == 0
    mapping = _mapping(tmp_path)
    assert [line["key"] for line in mapping] == [
        "po.0001",
        "po.0002",
        "gr.0001",
        "inv.0001",
        "gr.0002",
        "inv.0002",
        "inv.0003",
        "pay.0001",
    ]
    assert len(erp.committed) == ALL_DOCS
    assert {line["doctype"] for line in mapping} == {
        "Purchase Order",
        "Purchase Receipt",
        "Purchase Invoice",
        "Payment Entry",
    }


def test_the_report_holds_the_progress_counts(tmp_path: Path) -> None:
    execute(FakeErp(), FIXTURE, tmp_path)
    report = json.loads((tmp_path / LOAD_ID / "report.json").read_text(encoding="utf-8"))
    assert report["load_id"] == LOAD_ID
    assert report["docs_total"] == ALL_DOCS
    assert report["docs_done"] == ALL_DOCS
    assert report["errors"] == 0


def test_a_goods_receipt_uses_the_row_of_its_own_po_item(tmp_path: Path) -> None:
    erp = FakeErp()
    execute(erp, FIXTURE, tmp_path)
    po_name, row_name = erp.committed_rows["poi.0001.1"]
    receipts = [call for call in erp.calls if call[0] == "pr" and call[1] == po_name]
    assert receipts[0][2] == row_name
    assert receipts[0][3] == {"qty": "10", "received_qty": "10", "rate": "10.00"}


def test_an_on_hold_invoice_is_held_with_its_comment(tmp_path: Path) -> None:
    erp = FakeErp()
    execute(erp, FIXTURE, tmp_path)
    held_name = erp.committed["inv.0002"][1]
    assert erp.holds == [(held_name, "Price check with supplier")]


def test_a_payment_is_made_against_its_invoice(tmp_path: Path) -> None:
    erp = FakeErp()
    execute(erp, FIXTURE, tmp_path)
    invoice_name = erp.committed["inv.0001"][1]
    assert ("pe", invoice_name, "100.00") in erp.calls


def test_a_second_run_creates_nothing(tmp_path: Path) -> None:
    erp = FakeErp()
    execute(erp, FIXTURE, tmp_path)
    again = execute(erp, FIXTURE, tmp_path)
    assert again["created"] == {}
    assert again["existing"] == {
        "Purchase Order": 2,
        "Purchase Receipt": 2,
        "Purchase Invoice": 3,
        "Payment Entry": 1,
    }
    assert len(_mapping(tmp_path)) == ALL_DOCS


def test_an_existing_document_stays_in_the_mapping(tmp_path: Path) -> None:
    erp = FakeErp()
    erp.committed["po.0001"] = ("Purchase Order", "PO-EXIST")
    erp.committed_rows["poi.0001.1"] = ("PO-EXIST", "ROW-EXIST")
    erp.committed_rows["poi.0001.2"] = ("PO-EXIST", "ROW-EXIST-2")
    result = execute(erp, FIXTURE, tmp_path, limit=3)
    assert result["existing"] == {"Purchase Order": 1}
    mapping = _mapping(tmp_path)
    assert mapping[0] == {"doctype": "Purchase Order", "key": "po.0001", "name": "PO-EXIST"}
    receipt = next(call for call in erp.calls if call[0] == "pr")
    assert receipt[1] == "PO-EXIST"
    assert receipt[2] == "ROW-EXIST"


def test_a_grand_total_difference_stops_the_run_and_rolls_back(tmp_path: Path) -> None:
    erp = FakeErp(bad_total_keys={"po.0002"})
    with pytest.raises(ProjectionError, match="grand total"):
        execute(erp, FIXTURE, tmp_path)
    assert erp.rollbacks == 1
    assert erp.committed == {}
    assert _mapping(tmp_path) == []
    errors = _errors(tmp_path)
    assert [error["key"] for error in errors] == ["po.0002"]
    assert "grand total" in errors[0]["error"]


def test_keep_going_records_the_failures_and_continues(tmp_path: Path) -> None:
    erp = FakeErp(fail_keys={"po.0002"})
    result = execute(erp, FIXTURE, tmp_path, commit_every=1, keep_going=True)
    # po.0002 fails; gr.0002 and inv.0003 need its PO and fail with it.
    assert result["errors"] == 3
    assert [error["key"] for error in _errors(tmp_path)] == ["po.0002", "gr.0002", "inv.0003"]
    assert result["created"] == {
        "Purchase Order": 1,
        "Purchase Receipt": 1,
        "Purchase Invoice": 2,
        "Payment Entry": 1,
    }


def test_a_failed_document_stops_the_run_with_its_key(tmp_path: Path) -> None:
    erp = FakeErp(fail_keys={"po.0001"})
    with pytest.raises(ProjectionError, match=r"stopped at po\.0001: simulated"):
        execute(erp, FIXTURE, tmp_path)
    assert _errors(tmp_path)[0]["key"] == "po.0001"
    assert erp.committed == {}


def test_commit_every_commits_in_batches(tmp_path: Path) -> None:
    erp = FakeErp()
    execute(erp, FIXTURE, tmp_path, commit_every=3)
    assert erp.commits == 3  # after documents 3 and 6, then the last two
    assert len(erp.committed) == ALL_DOCS


def test_the_mapping_is_written_at_each_commit(tmp_path: Path) -> None:
    erp = FakeErp(fail_keys={"po.0002"})
    execute(erp, FIXTURE, tmp_path, commit_every=1, keep_going=True)
    # po.0002 fails, gr.0002 and inv.0003 need it, and the other five commit one by one.
    assert [line["key"] for line in _mapping(tmp_path)] == [
        "po.0001",
        "gr.0001",
        "inv.0001",
        "inv.0002",
        "pay.0001",
    ]


def test_limit_projects_only_the_first_documents(tmp_path: Path) -> None:
    result = execute(FakeErp(), FIXTURE, tmp_path, limit=3)
    assert result["created"] == {"Purchase Order": 2, "Purchase Receipt": 1}


def test_commit_every_below_one_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="commit_every"):
        execute(FakeErp(), FIXTURE, tmp_path, commit_every=0)


def test_a_purchase_order_item_of_another_order_is_refused(tmp_path: Path) -> None:
    erp = FakeErp()
    erp.committed["po.0001"] = ("Purchase Order", "PO-OTHER")
    erp.committed_rows["poi.0001.1"] = ("PO-ELSEWHERE", "ROW-X")
    with pytest.raises(ProjectionError, match="another PO"):
        execute(erp, FIXTURE, tmp_path, limit=3)


def test_a_receipt_of_a_purchase_order_that_is_not_projected_is_refused(tmp_path: Path) -> None:
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if '"t":"po"' not in line]
    path = tmp_path / "input.jsonl"
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    with pytest.raises(ProjectionError, match="not projected"):
        execute(FakeErp(), path, tmp_path)


def test_an_invoice_of_an_unprojected_purchase_order_item_is_refused(tmp_path: Path) -> None:
    erp = FakeErp()
    erp.committed["po.0001"] = ("Purchase Order", "PO-1")
    with pytest.raises(ProjectionError, match="PO item"):
        execute(erp, FIXTURE, tmp_path, limit=3)


def test_a_payment_of_an_unprojected_invoice_is_refused(tmp_path: Path) -> None:
    erp = FakeErp()
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if '"t":"inv"' not in line and '"t":"gr"' not in line]
    path = tmp_path / "input.jsonl"
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    with pytest.raises(ProjectionError, match="not projected"):
        execute(erp, path, tmp_path)


def test_summarize_compares_the_input_with_the_numbers_in_erp(tmp_path: Path) -> None:
    class SummaryErp:
        def summary_numbers(self) -> dict[str, object]:
            return {
                "pos": 2,
                "receipts": 2,
                "invoices_with_po": 2,
                "invoices_without_po": 1,
                "payments": 1,
                "po_grand_total": "190.00",
                "outside_gl_window": 0,
                "outside_stock_window": 0,
                "docs_without_scenario_ts": 0,
                "open_pos": 1,
                "unpaid_invoices": 2,
                "po_required": "No",
            }

    result = summarize(SummaryErp(), FIXTURE)
    assert result["mismatch"] == []
    assert result["expected"]["pos"] == 2
    assert result["expected"]["po_grand_total"] == "190.00"


def test_summarize_reports_each_disagreement(tmp_path: Path) -> None:
    class SummaryErp:
        def summary_numbers(self) -> dict[str, object]:
            return {
                "pos": 1,
                "receipts": 2,
                "invoices_with_po": 2,
                "invoices_without_po": 1,
                "payments": 1,
                "po_grand_total": "190.00",
                "outside_gl_window": 3,
                "outside_stock_window": 0,
                "docs_without_scenario_ts": 0,
                "open_pos": 0,
                "unpaid_invoices": 0,
                "po_required": "Yes",
            }

    result = summarize(SummaryErp(), FIXTURE)
    assert result["mismatch"] == ["outside_gl_window", "po_required", "pos"]


# -- frappe adapter, against a fake frappe module --------------------------------------------------


class FakeDoc:
    def __init__(self, record: Mapping[str, Any], counter: list[int]) -> None:
        counter[0] += 1
        self.doctype = str(record.get("doctype", ""))
        self.record = dict(record)
        self.name = f"{self.doctype}-{counter[0]}"
        self.items = [
            SimpleNamespace(name=f"{self.name}-row-{i}", purchase_order_item=None, **dict(item))
            for i, item in enumerate(record.get("items", []), start=1)
        ]
        self.references = [SimpleNamespace(allocated_amount=Decimal("0"))]
        self.grand_total = sum(
            (Decimal(item["qty"]) * Decimal(item["rate"]) for item in record.get("items", [])),
            Decimal("0"),
        )
        self.submitted = False
        self.inserted = False

    def append(self, fieldname: str, values: Mapping[str, Any]) -> SimpleNamespace:
        row = SimpleNamespace(name=f"{self.name}-row-{len(self.items) + 1}", **dict(values))
        self.items.append(row)
        return row

    def insert(self, **_: Any) -> FakeDoc:
        self.inserted = True
        return self

    def submit(self) -> None:
        self.submitted = True

    def update(self, values: Mapping[str, Any]) -> None:
        self.record.update(values)


class FakeFrappe:
    def __init__(self) -> None:
        self.counter = [0]
        self.calls: list[tuple[Any, ...]] = []
        self.rows: dict[str, list[SimpleNamespace]] = {
            "Purchase Order": [SimpleNamespace(name="PO-1", ct_source_key="po.0001")],
            "Purchase Receipt": [],
            "Purchase Invoice": [],
            "Payment Entry": [],
        }
        self.sql_rows: list[tuple[Any, ...]] = []
        self.set_values: list[tuple[Any, ...]] = []
        self.commits = 0
        self.rollbacks = 0
        self.db = SimpleNamespace(
            sql=self._sql,
            set_value=self._set_value,
            commit=self._commit,
            rollback=self._rollback,
            get_single_value=lambda doctype, field: "No",
            get_value=self._get_value,
        )
        self.flags = SimpleNamespace(mute_emails=False)
        self.drafts: list[FakeDoc] = []  # every draft made by make_purchase_receipt / _invoice
        self.po_item_rows: dict[str, dict[str, Any]] = {
            name: {
                "parent": "PO-1",
                "item_code": f"ITEM-{name[-1]}",
                "item_name": f"Item {name[-1]}",
                "description": f"Item {name[-1]}",
                "uom": "Nos",
                "stock_uom": "Nos",
                "conversion_factor": 1,
                "warehouse": "Stores - C0",
                "expense_account": "Stock Received But Not Billed - C0",
                "cost_center": "Main - C0",
                "project": None,
            }
            for name in ("ROW-A", "ROW-B", "ROW-C")
        }

    def _get_value(self, doctype: str, name: str, fields: Any, as_dict: bool = False) -> Any:
        self.calls.append(("get_value", doctype, name))
        if doctype != "Purchase Order Item" or name not in self.po_item_rows:
            return None
        return dict(self.po_item_rows[name])

    def _sql(self, query: str, values: Any = ()) -> list[tuple[Any, ...]]:
        self.calls.append(("sql", query, tuple(values)))
        return list(self.sql_rows)

    def _set_value(self, doctype: str, name: str, values: Mapping[str, Any]) -> None:
        self.set_values.append((doctype, name, dict(values)))

    def _commit(self) -> None:
        self.commits += 1

    def _rollback(self) -> None:
        self.rollbacks += 1

    def set_user(self, user: str) -> None:
        self.calls.append(("set_user", user))

    def get_cached_value(self, doctype: str, name: str, field: str) -> str | None:
        return "Cash In Hand - C0" if field == "default_cash_account" else None

    def get_all(
        self, doctype: str, filters: Any = None, fields: Any = None
    ) -> list[SimpleNamespace]:
        self.calls.append(("get_all", doctype))
        return list(self.rows[doctype])

    def get_doc(self, record: Mapping[str, Any]) -> FakeDoc:
        self.calls.append(("get_doc", record.get("doctype")))
        return FakeDoc(record, self.counter)


def _install_erpnext(monkeypatch: pytest.MonkeyPatch, fake: FakeFrappe) -> None:
    def make_receipt(po_name: str) -> FakeDoc:
        fake.calls.append(("make_purchase_receipt", po_name))
        draft = FakeDoc({"doctype": "Purchase Receipt"}, fake.counter)
        fake.drafts.append(draft)
        draft.items = [
            SimpleNamespace(name="R1", purchase_order_item="ROW-A"),
            SimpleNamespace(name="R2", purchase_order_item="ROW-B"),
        ]
        return draft

    def make_invoice(po_name: str) -> FakeDoc:
        fake.calls.append(("make_purchase_invoice", po_name))
        draft = FakeDoc({"doctype": "Purchase Invoice"}, fake.counter)
        fake.drafts.append(draft)
        # ERPNext v16: a Purchase Invoice Item links to its PO row by po_detail
        draft.items = [SimpleNamespace(name="I1", po_detail="ROW-A")]
        return draft

    def payment_entry(doctype: str, name: str) -> FakeDoc:
        fake.calls.append(("get_payment_entry", doctype, name))
        return FakeDoc({"doctype": "Payment Entry"}, fake.counter)

    po_module = types.ModuleType("erpnext.buying.doctype.purchase_order.purchase_order")
    po_module.make_purchase_receipt = make_receipt  # type: ignore[attr-defined]
    po_module.make_purchase_invoice = make_invoice  # type: ignore[attr-defined]
    pe_module = types.ModuleType("erpnext.accounts.doctype.payment_entry.payment_entry")
    pe_module.get_payment_entry = payment_entry  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules, "erpnext.buying.doctype.purchase_order.purchase_order", po_module
    )
    monkeypatch.setitem(
        sys.modules, "erpnext.accounts.doctype.payment_entry.payment_entry", pe_module
    )


@pytest.fixture
def fake_frappe(monkeypatch: pytest.MonkeyPatch) -> FakeFrappe:
    fake = FakeFrappe()
    monkeypatch.setitem(sys.modules, "frappe", fake)
    _install_erpnext(monkeypatch, fake)
    return fake


def test_frappe_erp_begins_as_administrator_and_mutes_mail(fake_frappe: FakeFrappe) -> None:
    FrappeErp().begin()
    assert ("set_user", "Administrator") in fake_frappe.calls
    assert fake_frappe.flags.mute_emails is True


def test_frappe_erp_reads_the_cash_account_and_refuses_a_missing_one(
    fake_frappe: FakeFrappe, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert FrappeErp().cash_account("companyID_0000") == "Cash In Hand - C0"
    monkeypatch.setattr(fake_frappe, "get_cached_value", lambda *args: None)
    with pytest.raises(ProjectionError, match="cash account"):
        FrappeErp().cash_account("companyID_0000")


def test_frappe_erp_lists_existing_documents_and_purchase_order_items(
    fake_frappe: FakeFrappe,
) -> None:
    fake_frappe.rows["Purchase Order Item"] = [
        SimpleNamespace(name="ROW-1", parent="PO-1", ct_source_key="poi.0001.1")
    ]
    erp = FrappeErp()
    assert erp.existing() == {("Purchase Order", "po.0001"): "PO-1"}
    assert erp.po_item_rows() == {"poi.0001.1": ("PO-1", "ROW-1")}


def test_frappe_erp_inserts_and_submits_a_purchase_order(fake_frappe: FakeFrappe) -> None:
    doc = {
        "doctype": "Purchase Order",
        "ct_source_key": "po.0009",
        "items": [
            {"ct_source_key": "poi.0009.1", "qty": "2", "rate": "5.00"},
            {"ct_source_key": "poi.0009.2", "qty": "1", "rate": "3.00"},
        ],
    }
    name, total, rows = FrappeErp().insert_po(doc)
    assert name.startswith("Purchase Order-")
    assert total == Decimal("13.00")
    assert set(rows) == {"poi.0009.1", "poi.0009.2"}


def test_frappe_erp_keeps_only_the_receipt_row_of_its_item(fake_frappe: FakeFrappe) -> None:
    name = FrappeErp().insert_pr(
        "PO-1",
        "ROW-A",
        {"ct_source_key": "gr.0001", "posting_date": "2019-03-08"},
        {"qty": "10"},
    )
    assert name.startswith("Purchase Receipt-")
    assert ("make_purchase_receipt", "PO-1") in fake_frappe.calls


def test_frappe_erp_refuses_a_receipt_draft_without_its_row(fake_frappe: FakeFrappe) -> None:
    with pytest.raises(ProjectionError, match="row"):
        FrappeErp().insert_pr("PO-1", "ROW-NONE", {"ct_source_key": "gr.9"}, {})


def test_frappe_erp_invoices_a_purchase_order_and_standalone(fake_frappe: FakeFrappe) -> None:
    linked = FrappeErp().insert_pi_from_po(
        "PO-1", "ROW-A", {"ct_source_key": "inv.1"}, {"qty": "1"}
    )
    standalone = FrappeErp().insert_pi(
        {"doctype": "Purchase Invoice", "ct_source_key": "inv.2", "items": []}
    )
    assert linked.startswith("Purchase Invoice-")
    assert standalone.startswith("Purchase Invoice-")
    assert ("make_purchase_invoice", "PO-1") in fake_frappe.calls


def test_frappe_erp_refuses_an_invoice_draft_without_its_po_row(fake_frappe: FakeFrappe) -> None:
    with pytest.raises(ProjectionError, match="row"):
        FrappeErp().insert_pi_from_po("PO-1", "ROW-NONE", {"ct_source_key": "inv.9"}, {})


def test_frappe_erp_rebuilds_an_invoice_row_that_erpnext_left_out(fake_frappe: FakeFrappe) -> None:
    # ERPNext's mapping leaves out a PO row that is already fully billed; BPI bills it again
    name = FrappeErp().insert_pi_from_po(
        "PO-1", "ROW-C", {"ct_source_key": "inv.3"}, {"qty": "2", "rate": "5.00"}
    )
    assert name.startswith("Purchase Invoice-")
    (row,) = fake_frappe.drafts[-1].items
    assert (row.po_detail, row.purchase_order) == ("ROW-C", "PO-1")
    assert (row.item_code, row.qty, row.rate) == ("ITEM-C", "2", "5.00")


def test_frappe_erp_rebuilds_a_receipt_row_that_erpnext_left_out(fake_frappe: FakeFrappe) -> None:
    # ERPNext's mapping leaves out a PO row that is already fully received
    name = FrappeErp().insert_pr("PO-1", "ROW-C", {"ct_source_key": "gr.7"}, {"qty": "4"})
    assert name.startswith("Purchase Receipt-")
    (row,) = fake_frappe.drafts[-1].items
    assert (row.purchase_order_item, row.purchase_order) == ("ROW-C", "PO-1")
    assert (row.item_code, row.qty) == ("ITEM-C", "4")


def test_frappe_erp_refuses_a_rebuilt_row_of_another_order(fake_frappe: FakeFrappe) -> None:
    with pytest.raises(ProjectionError, match="not a row"):
        FrappeErp().insert_pi_from_po("PO-2", "ROW-C", {"ct_source_key": "inv.4"}, {})


def test_frappe_erp_pays_the_invoice_with_one_reference(fake_frappe: FakeFrappe) -> None:
    name = FrappeErp().insert_pe("PI-9", {"ct_source_key": "pay.0001"}, "100.00")
    assert name.startswith("Payment Entry-")
    assert ("get_payment_entry", "Purchase Invoice", "PI-9") in fake_frappe.calls


def test_frappe_erp_holds_an_invoice_and_comments_on_it(fake_frappe: FakeFrappe) -> None:
    FrappeErp().hold("PI-9", "Price check with supplier")
    assert fake_frappe.set_values == [
        ("Purchase Invoice", "PI-9", {"on_hold": 1, "hold_comment": "Price check with supplier"})
    ]
    assert ("get_doc", "Comment") in fake_frappe.calls


def test_frappe_erp_commits_and_rolls_back(fake_frappe: FakeFrappe) -> None:
    erp = FrappeErp()
    erp.commit()
    erp.rollback()
    assert (fake_frappe.commits, fake_frappe.rollbacks) == (1, 1)


def test_frappe_erp_summary_numbers_read_each_count(fake_frappe: FakeFrappe) -> None:
    class Canned(FrappeErp):
        def scalar(self, query: str) -> Any:
            return 1

        def pair(self, query: str) -> tuple[Any, Any]:
            return (2, Decimal("190.00"))

    numbers = Canned().summary_numbers()
    assert numbers["po_grand_total"] == "190.00"
    assert numbers["po_required"] == "No"
    assert numbers["pos"] == 2
    assert numbers["outside_gl_window"] == 1


def test_run_module_exposes_the_bench_entry_points() -> None:
    assert callable(run.run)
    assert callable(run.summary)
