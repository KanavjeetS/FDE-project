"""Projection of the transactions into ERPNext v16 (Phase 3, task 3.19, spec section 8.2).

Run inside the backend container, after masters.run and before backfill.run:
    bench --site <site> execute ct_hooks.projection.run.run --kwargs '{...}'

Documents are created in file order (time, then po, gr, inv, pay). A document whose key already
exists is skipped, so a resumed run is safe. Work is committed every `commit_every` documents; the
mapping file (key, doctype, name) is rewritten at each commit with every committed document, so a
rolled-back batch never reaches the mapping. A failure rolls the open batch back and stops the run
(or records the error and goes on with keep_going). ERPNext calls go through the Erp gateway:
FrappeErp is the real one, and the orchestration is tested against an in-memory gateway.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Protocol

from ct_hooks.projection.input import (
    GoodsReceipt,
    Invoice,
    Item,
    Meta,
    Payment,
    PurchaseOrder,
    Supplier,
    read,
)
from ct_hooks.projection.plan import (
    DOCTYPE_OF_PREFIX,
    Context,
    pe_overrides,
    pi_item_overrides,
    pi_overrides,
    pi_standalone_doc,
    po_doc,
    pr_item_overrides,
    pr_overrides,
)

MAPPING_NAME: Final[str] = "mapping.jsonl"
ERRORS_NAME: Final[str] = "errors.jsonl"
REPORT_NAME: Final[str] = "report.json"
ERROR_TEXT_MAX: Final[int] = 500
HOLD_TEXT: Final[str] = "Historical hold"
TOTAL_TOLERANCE: Final[Decimal] = Decimal("0.01")
DOCUMENTS: Final = (PurchaseOrder, GoodsReceipt, Invoice, Payment)
DOCTYPES_WITH_SCENARIO_TS: Final[tuple[str, ...]] = (
    "Purchase Order",
    "Purchase Receipt",
    "Purchase Invoice",
    "Payment Entry",
)
SUMMARY_QUERIES: Final[dict[str, str]] = {
    "receipts": (
        "SELECT COUNT(*) FROM `tabPurchase Receipt` "
        "WHERE docstatus = 1 AND ct_source_key IS NOT NULL"
    ),
    "invoices_with_po": (
        "SELECT COUNT(DISTINCT pi.name) FROM `tabPurchase Invoice` AS pi "
        "JOIN `tabPurchase Invoice Item` AS it ON it.parent = pi.name "
        "WHERE pi.docstatus = 1 AND pi.ct_source_key IS NOT NULL AND it.purchase_order IS NOT NULL"
    ),
    "invoices_without_po": (
        "SELECT COUNT(*) FROM `tabPurchase Invoice` AS pi WHERE pi.docstatus = 1 "
        "AND pi.ct_source_key IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM `tabPurchase Invoice Item` AS it "
        "WHERE it.parent = pi.name AND it.purchase_order IS NOT NULL)"
    ),
    "payments": (
        "SELECT COUNT(*) FROM `tabPayment Entry` WHERE docstatus = 1 AND ct_source_key IS NOT NULL"
    ),
    "outside_gl_window": (
        "SELECT COUNT(*) FROM `tabGL Entry` WHERE is_cancelled = 0 "
        "AND (posting_date < '2017-01-01' OR posting_date > '2019-12-31')"
    ),
    "outside_stock_window": (
        "SELECT COUNT(*) FROM `tabStock Ledger Entry` WHERE is_cancelled = 0 "
        "AND (posting_date < '2017-01-01' OR posting_date > '2019-12-31')"
    ),
    "open_pos": (
        "SELECT COUNT(*) FROM `tabPurchase Order` "
        "WHERE docstatus = 1 AND ct_source_key IS NOT NULL "
        "AND status IN ('To Receive and Bill', 'To Receive')"
    ),
    "unpaid_invoices": (
        "SELECT COUNT(*) FROM `tabPurchase Invoice` WHERE docstatus = 1 "
        "AND ct_source_key IS NOT NULL AND outstanding_amount > 0"
    ),
}
POS_SQL: Final[str] = (
    "SELECT COUNT(*), SUM(grand_total) FROM `tabPurchase Order` "
    "WHERE docstatus = 1 AND ct_source_key IS NOT NULL"
)


class ProjectionError(RuntimeError):
    """A document cannot be projected, or the ERPNext side disagrees with the input."""


class Erp(Protocol):
    """The ERPNext calls the projection makes. FrappeErp is the real one."""

    def begin(self) -> None: ...
    def cash_account(self, company: str) -> str: ...
    def existing(self) -> dict[tuple[str, str], str]: ...
    def po_item_rows(self) -> dict[str, tuple[str, str]]: ...
    def insert_po(self, doc: Mapping[str, Any]) -> tuple[str, Decimal, dict[str, str]]: ...
    def insert_pr(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str: ...
    def insert_pi_from_po(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str: ...
    def insert_pi(self, doc: Mapping[str, Any]) -> str: ...
    def insert_pe(self, pi_name: str, header: Mapping[str, Any], amount: str) -> str: ...
    def hold(self, name: str, comment: str) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


def _doctype(key: str) -> str:
    return DOCTYPE_OF_PREFIX[key.split(".", 1)[0]]


def _money(value: Decimal) -> str:
    return str(value)


def _write_atomic(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


class _Run:
    """One pass over the documents of one input file. Holds the names and the open batch."""

    def __init__(
        self,
        erp: Erp,
        ctx: Context,
        docs: list[Any],
        out: Path,
        load_id: str,
        options: tuple[int, bool, Callable[[], float]],
    ) -> None:
        self.erp = erp
        self.ctx = ctx
        self.docs = docs
        self.out = out
        self.load_id = load_id
        self.commit_every, self.keep_going, self.clock = options
        self.order = {doc.key: index for index, doc in enumerate(docs)}
        self.names: dict[str, str] = {}
        self.po_rows: dict[str, tuple[str, str]] = {}
        self.confirmed: dict[str, tuple[str, str]] = {}  # committed: key -> (doctype, name)
        self.batch: dict[str, tuple[str, str]] = {}  # created since the last commit
        self.created: Counter[str] = Counter()
        self.existing: Counter[str] = Counter()
        self.errors = 0
        self.processed = 0
        self.started = self.clock()

    # -- state -------------------------------------------------------------------------------------

    def load(self) -> None:
        """Read the committed state from ERPNext (after a rollback this is what remains)."""
        self.names = {key: name for (_doctype, key), name in self.erp.existing().items()}
        self.po_rows = dict(self.erp.po_item_rows())

    def flush(self) -> None:
        self.erp.commit()
        for key, (doctype, name) in self.batch.items():
            self.confirmed[key] = (doctype, name)
            self.created[doctype] += 1
        self.batch.clear()
        self.write_state()

    def write_state(self) -> None:
        lines = [
            {"key": key, "doctype": doctype, "name": name}
            for key, (doctype, name) in sorted(
                self.confirmed.items(), key=lambda item: self.order[item[0]]
            )
        ]
        _write_atomic(
            self.out / MAPPING_NAME,
            "".join(json.dumps(line, sort_keys=True) + "\n" for line in lines),
        )
        elapsed = self.clock() - self.started
        report = {
            "load_id": self.load_id,
            "docs_total": len(self.docs),
            "docs_done": self.processed,
            "created": dict(sorted(self.created.items())),
            "existing": dict(sorted(self.existing.items())),
            "errors": self.errors,
            "seconds": round(elapsed, 3),
            "docs_per_second": round(self.processed / elapsed, 2) if elapsed > 0 else 0.0,
        }
        _write_atomic(self.out / REPORT_NAME, json.dumps(report, sort_keys=True, indent=2) + "\n")

    def fail(self, doc: Any, error: Exception) -> None:
        self.erp.rollback()
        self.batch.clear()
        self.load()
        self.errors += 1
        record = {
            "key": doc.key,
            "doctype": _doctype(doc.key),
            "error": str(error)[:ERROR_TEXT_MAX],
        }
        with (self.out / ERRORS_NAME).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")

    # -- the pass ----------------------------------------------------------------------------------

    def run(self) -> None:
        self.load()
        self.confirmed = {
            key: (_doctype(key), self.names[key]) for key in self.order if key in self.names
        }
        for doc in self.docs:
            key = doc.key
            if key in self.names:
                self.existing[_doctype(key)] += 1
                self.processed += 1
                continue
            try:
                name = self.create(doc)
            except Exception as error:
                self.fail(doc, error)
                self.write_state()
                if not self.keep_going:
                    raise ProjectionError(f"stopped at {key}: {error}") from error
                continue
            self.names[key] = name
            self.batch[key] = (_doctype(key), name)
            self.processed += 1
            if len(self.batch) >= self.commit_every:
                self.flush()
        self.flush()

    def result(self) -> dict[str, Any]:
        elapsed = self.clock() - self.started
        return {
            "created": dict(sorted(self.created.items())),
            "existing": dict(sorted(self.existing.items())),
            "errors": self.errors,
            "seconds": round(elapsed, 3),
            "docs_per_second": round(self.processed / elapsed, 2) if elapsed > 0 else 0.0,
        }

    # -- one document ------------------------------------------------------------------------------

    def create(self, doc: Any) -> str:
        if isinstance(doc, PurchaseOrder):
            name, total, rows = self.erp.insert_po(po_doc(doc, self.ctx))
            if total != doc.grand_total:
                raise ProjectionError(
                    f"PO grand total {total} differs from the input {doc.grand_total}"
                )
            for poi, row in rows.items():
                self.po_rows[poi] = (name, row)
            return name
        if isinstance(doc, GoodsReceipt):
            po_name = self._po_name(doc.po)
            row = self._po_row(doc.poi, po_name)
            return self.erp.insert_pr(po_name, row, pr_overrides(doc), pr_item_overrides(doc))
        if isinstance(doc, Invoice):
            if doc.po is None:
                name = self.erp.insert_pi(pi_standalone_doc(doc, self.ctx))
            else:
                if doc.poi is None:
                    raise ProjectionError(f"invoice {doc.key} has a PO but no PO item")
                po_name = self._po_name(doc.po)
                row = self._po_row(doc.poi, po_name)
                name = self.erp.insert_pi_from_po(
                    po_name, row, pi_overrides(doc), pi_item_overrides(doc)
                )
            if doc.on_hold:
                self.erp.hold(name, doc.hold_comment or HOLD_TEXT)
            return name
        return self.erp.insert_pe(
            self._name_of(doc.inv), pe_overrides(doc, self.ctx), _money(doc.amount)
        )

    def _name_of(self, key: str) -> str:
        name = self.names.get(key)
        if name is None:
            raise ProjectionError(f"{key} is not projected")
        return name

    def _po_name(self, key: str) -> str:
        name = self.names.get(key)
        if name is None:
            raise ProjectionError(f"purchase order {key} is not projected")
        return name

    def _po_row(self, poi: str, po_name: str) -> str:
        entry = self.po_rows.get(poi)
        if entry is None:
            raise ProjectionError(f"PO item {poi} is not projected")
        if entry[0] != po_name:
            raise ProjectionError(f"PO item {poi} belongs to another PO")
        return entry[1]


def execute(
    erp: Erp,
    input_path: str | Path,
    out_dir: str | Path,
    *,
    commit_every: int = 500,
    keep_going: bool = False,
    limit: int | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Project the documents of the input file through the gateway; return the counts of the run."""
    if commit_every < 1:
        raise ValueError("commit_every must be at least 1")
    records = list(read(input_path))
    meta = records[0]
    if not isinstance(meta, Meta):  # read() guarantees the meta line; this narrows the type
        raise ProjectionError("the input file has no meta record")
    docs = [record for record in records if isinstance(record, DOCUMENTS)]
    if limit is not None:
        docs = docs[:limit]
    erp.begin()
    ctx = Context(
        company=meta.company,
        abbr=meta.abbr,
        cash_account=erp.cash_account(meta.company),
        suppliers={r.key: r.code for r in records if isinstance(r, Supplier)},
        items={r.key: r.code for r in records if isinstance(r, Item)},
    )
    out = Path(out_dir) / meta.load_id
    out.mkdir(parents=True, exist_ok=True)
    run = _Run(erp, ctx, docs, out, meta.load_id, (commit_every, keep_going, clock))
    run.run()
    return run.result()


# -- summary ---------------------------------------------------------------------------------------


def summarize(erp: Any, input_path: str | Path) -> dict[str, Any]:
    """The G3.10 numbers: what the input says ERPNext must hold, against what ERPNext reports."""
    docs = [record for record in read(input_path) if isinstance(record, DOCUMENTS)]
    orders = [d for d in docs if isinstance(d, PurchaseOrder)]
    invoices = [d for d in docs if isinstance(d, Invoice)]
    with_po = sum(1 for invoice in invoices if invoice.po is not None)
    expected: dict[str, Any] = {
        "pos": len(orders),
        "receipts": sum(1 for d in docs if isinstance(d, GoodsReceipt)),
        "invoices_with_po": with_po,
        "invoices_without_po": len(invoices) - with_po,
        "payments": sum(1 for d in docs if isinstance(d, Payment)),
        "po_grand_total": str(sum((order.grand_total for order in orders), Decimal("0"))),
        "outside_gl_window": 0,
        "outside_stock_window": 0,
        "docs_without_scenario_ts": 0,
        "po_required": "No",
    }
    numbers: dict[str, Any] = erp.summary_numbers()
    mismatch: list[str] = []
    for key, value in expected.items():
        got = numbers.get(key)
        if key == "po_grand_total":
            if got is None or abs(Decimal(str(got)) - Decimal(value)) > TOTAL_TOLERANCE:
                mismatch.append(key)
        elif str(got) != str(value):
            mismatch.append(key)
    return {"expected": expected, "erp": numbers, "mismatch": sorted(mismatch)}


# -- the real ERPNext gateway ----------------------------------------------------------------------


def _frappe() -> Any:
    import frappe

    return frappe


PR_ROW_LINK: Final[str] = "purchase_order_item"  # Purchase Receipt Item -> PO Item (v16)
PI_ROW_LINK: Final[str] = "po_detail"  # Purchase Invoice Item -> PO Item (v16)


PO_ROW_FIELDS: Final[tuple[str, ...]] = (
    "item_code",
    "item_name",
    "description",
    "uom",
    "stock_uom",
    "conversion_factor",
    "warehouse",
    "expense_account",
    "cost_center",
    "project",
)


def _keep_only(draft: Any, po_name: str, row_name: str, link: str) -> None:
    """Leave the draft with the one row of the PO item, which the mapping may have left out.

    ERPNext's mapping drops a PO row that is already fully billed (invoice) or fully received
    (receipt). BPI bills and receives the same PO row more than once, and the projection allows
    over-billing and over-receipt, so the row is then built from the PO row, with the same link.
    """
    rows = [row for row in draft.items if getattr(row, link, None) == row_name]
    if len(rows) > 1:
        raise ProjectionError(f"the draft has {len(rows)} rows for PO item {row_name}, not one")
    if rows:
        draft.items = rows
        return
    po_row = _frappe().db.get_value(
        "Purchase Order Item", row_name, ("parent", *PO_ROW_FIELDS), as_dict=True
    )
    if not po_row or po_row.get("parent") != po_name:
        raise ProjectionError(f"PO item {row_name} is not a row of {po_name}")
    draft.items = []
    draft.append(
        "items",
        {
            **{field: po_row.get(field) for field in PO_ROW_FIELDS},
            "purchase_order": po_name,
            link: row_name,
        },
    )


def _set_row(row: Any, values: Mapping[str, Any]) -> None:
    for name, value in values.items():
        setattr(row, name, value)


class FrappeErp:
    """The Erp gateway over frappe. Runs inside the backend container only."""

    def begin(self) -> None:
        frappe = _frappe()
        frappe.set_user("Administrator")
        frappe.flags.mute_emails = True

    def cash_account(self, company: str) -> str:
        account = _frappe().get_cached_value("Company", company, "default_cash_account")
        if not account:
            raise ProjectionError(f"Company {company} has no default cash account")
        return str(account)

    def existing(self) -> dict[tuple[str, str], str]:
        frappe = _frappe()
        found: dict[tuple[str, str], str] = {}
        for doctype in DOCTYPE_OF_PREFIX.values():
            rows = frappe.get_all(
                doctype, filters={"ct_source_key": ["is", "set"]}, fields=["name", "ct_source_key"]
            )
            for row in rows:
                found[(doctype, row.ct_source_key)] = row.name
        return found

    def po_item_rows(self) -> dict[str, tuple[str, str]]:
        rows = _frappe().get_all(
            "Purchase Order Item",
            filters={"ct_source_key": ["is", "set"]},
            fields=["name", "parent", "ct_source_key"],
        )
        return {row.ct_source_key: (row.parent, row.name) for row in rows}

    def insert_po(self, doc: Mapping[str, Any]) -> tuple[str, Decimal, dict[str, str]]:
        order = _frappe().get_doc(dict(doc))
        order.insert()
        order.submit()
        rows = {row.ct_source_key: row.name for row in order.items}
        return order.name, Decimal(str(order.grand_total)), rows

    def insert_pr(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str:
        from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

        receipt = make_purchase_receipt(po_name)
        _keep_only(receipt, po_name, row_name, PR_ROW_LINK)
        receipt.update(dict(header))
        _set_row(receipt.items[0], item)
        receipt.insert()
        receipt.submit()
        return str(receipt.name)

    def insert_pi_from_po(
        self, po_name: str, row_name: str, header: Mapping[str, Any], item: Mapping[str, Any]
    ) -> str:
        from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice

        invoice = make_purchase_invoice(po_name)
        _keep_only(invoice, po_name, row_name, PI_ROW_LINK)
        invoice.update(dict(header))
        _set_row(invoice.items[0], item)
        invoice.insert()
        invoice.submit()
        return str(invoice.name)

    def insert_pi(self, doc: Mapping[str, Any]) -> str:
        invoice = _frappe().get_doc(dict(doc))
        invoice.insert()
        invoice.submit()
        return str(invoice.name)

    def insert_pe(self, pi_name: str, header: Mapping[str, Any], amount: str) -> str:
        from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

        payment = get_payment_entry("Purchase Invoice", pi_name)
        if len(payment.references) != 1:
            raise ProjectionError(
                f"the payment draft has {len(payment.references)} references, not one"
            )
        payment.update(dict(header))
        _set_row(payment.references[0], {"allocated_amount": Decimal(amount)})
        payment.insert()
        payment.submit()
        return str(payment.name)

    def hold(self, name: str, comment: str) -> None:
        frappe = _frappe()
        frappe.db.set_value("Purchase Invoice", name, {"on_hold": 1, "hold_comment": comment})
        frappe.get_doc(
            {
                "doctype": "Comment",
                "comment_type": "Comment",
                "reference_doctype": "Purchase Invoice",
                "reference_name": name,
                "content": comment,
            }
        ).insert(ignore_permissions=True)

    def commit(self) -> None:
        _frappe().db.commit()

    def rollback(self) -> None:
        _frappe().db.rollback()

    def scalar(self, query: str) -> Any:
        rows = _frappe().db.sql(query)
        return rows[0][0] if rows else 0

    def pair(self, query: str) -> tuple[Any, Any]:
        rows = _frappe().db.sql(query)
        return rows[0] if rows else (0, None)

    def summary_numbers(self) -> dict[str, Any]:
        count, total = self.pair(POS_SQL)
        numbers: dict[str, Any] = {
            "pos": count,
            "po_grand_total": str(total if total is not None else 0),
        }
        for name, query in SUMMARY_QUERIES.items():
            numbers[name] = self.scalar(query)
        numbers["docs_without_scenario_ts"] = sum(
            self.scalar(
                f"SELECT COUNT(*) FROM `tab{doctype}` "  # noqa: S608
                "WHERE ct_source_key IS NOT NULL AND ct_scenario_ts IS NULL"
            )
            for doctype in DOCTYPES_WITH_SCENARIO_TS
        )
        numbers["po_required"] = str(
            _frappe().db.get_single_value("Buying Settings", "po_required")
        )
        return numbers


def run(
    input_path: str,
    out_dir: str,
    commit_every: int = 500,
    keep_going: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """The bench entry point of the transactions stage."""
    return execute(
        FrappeErp(),
        input_path,
        out_dir,
        commit_every=commit_every,
        keep_going=keep_going,
        limit=limit,
    )


def summary(input_path: str) -> dict[str, Any]:
    """The bench entry point of the G3.10 summary (read only)."""
    return summarize(FrappeErp(), input_path)
