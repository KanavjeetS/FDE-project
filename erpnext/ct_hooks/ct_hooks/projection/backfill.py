"""Creation time and owner of the projected documents (task 3.19, spec section 8.2, backfill.py).

Run inside the backend container, after run.run:
    bench --site <site> execute ct_hooks.projection.backfill.run --kwargs '{...}'

Projected documents are created now, so their creation time and owner are back-filled from the
input: creation = ct_scenario_ts of the document's event, owner = the mapped user's email. One
temporary table (ct_backfill) holds one row per mapped document; each doctype and its child table
get one UPDATE joined on it, changing only the rows whose creation or owner differ. `modified` is
not touched (sync reads it). A second run changes 0 rows and writes no comment.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, Protocol

from ct_hooks.projection.input import (
    GoodsReceipt,
    Invoice,
    Meta,
    Payment,
    PurchaseOrder,
    User,
    read,
)
from ct_hooks.projection.plan import DOCTYPE_OF_PREFIX, scenario_ts

MAPPING_NAME: Final[str] = "mapping.jsonl"
COMPANY: Final[str] = "companyID_0000"
# Parent doctype, its table, then the child tables (joined on `parent`), in the order they run.
PARENTS: Final[tuple[tuple[str, str], ...]] = (
    ("Purchase Order", "tabPurchase Order"),
    ("Purchase Receipt", "tabPurchase Receipt"),
    ("Purchase Invoice", "tabPurchase Invoice"),
    ("Payment Entry", "tabPayment Entry"),
)
CHILDREN: Final[dict[str, tuple[str, ...]]] = {
    "Purchase Order": ("tabPurchase Order Item",),
    "Purchase Receipt": ("tabPurchase Receipt Item",),
    "Purchase Invoice": ("tabPurchase Invoice Item",),
    "Payment Entry": ("tabPayment Entry Reference",),
}
DOCUMENTS: Final = (PurchaseOrder, GoodsReceipt, Invoice, Payment)
CREATE_STAGE: Final[str] = (
    "CREATE TEMPORARY TABLE ct_backfill ("
    "doctype VARCHAR(140) NOT NULL, name VARCHAR(140) NOT NULL, "
    "owner VARCHAR(180) NOT NULL, creation DATETIME(6) NOT NULL, "
    "PRIMARY KEY (doctype, name))"
)
DIFFERS: Final[str] = "WHERE (t.creation, t.owner) <> (b.creation, b.owner)"


class BackfillError(RuntimeError):
    """The mapping and the input do not describe the same documents."""


class Db(Protocol):
    """The database calls of the back-fill. FrappeDb is the real one."""

    def sql(self, query: str, values: Sequence[object] = ()) -> list[tuple[Any, ...]]: ...
    def comment_company(self, content: str) -> None: ...
    def commit(self) -> None: ...


def _mapping(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise BackfillError(f"mapping file {path.name} is missing: run the projection first")
    lines: list[dict[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(raw)
        lines.append({"key": entry["key"], "doctype": entry["doctype"], "name": entry["name"]})
    return lines


def plan_rows(
    input_path: str | Path, out_dir: str | Path
) -> tuple[str, list[tuple[str, str, str, str]]]:
    """(load id, rows of (doctype, name, owner email, creation)) for every mapped document."""
    records = list(read(input_path))
    meta = records[0]
    if not isinstance(meta, Meta):  # read() guarantees the meta line; this narrows the type
        raise BackfillError("the input file has no meta record")
    users = {record.key: record.email for record in records if isinstance(record, User)}
    docs = {record.key: record for record in records if isinstance(record, DOCUMENTS)}
    rows: list[tuple[str, str, str, str]] = []
    for line in _mapping(Path(out_dir) / meta.load_id / MAPPING_NAME):
        key, doctype, name = line["key"], line["doctype"], line["name"]
        doc = docs.get(key)
        if doc is None:
            raise BackfillError(f"mapping key {key} is not in the input")
        if DOCTYPE_OF_PREFIX.get(key.split(".", 1)[0]) != doctype:
            raise BackfillError(f"doctype {doctype} does not match the key {key}")
        owner = users.get(doc.owner)
        if owner is None:
            raise BackfillError(f"the owner of {key} is not in the input")
        rows.append((doctype, name, owner, scenario_ts(doc.ts)))
    return meta.load_id, rows


def _apply(db: Db, table: str, link: str, doctype: str) -> int:
    """Set creation and owner of one table's rows from ct_backfill; return how many differed."""
    # Table names are fixed constants of this module; values travel as parameters.
    join = f"JOIN ct_backfill AS b ON b.name = {link} AND b.doctype = %s"
    count_sql = (
        f"SELECT COUNT(*) FROM `{table}` AS t {join} "  # noqa: S608
        f"{DIFFERS}"
    )
    update_sql = (
        f"UPDATE `{table}` AS t {join} "  # noqa: S608
        f"SET t.creation = b.creation, t.owner = b.owner {DIFFERS}"
    )
    counted = db.sql(count_sql, (doctype,))
    db.sql(update_sql, (doctype,))
    return int(counted[0][0])


def execute(db: Db, rows: Sequence[tuple[str, str, str, str]], load_id: str) -> dict[str, Any]:
    """Stage the rows, update each doctype and its children, comment if any row changed."""
    db.sql("DROP TEMPORARY TABLE IF EXISTS ct_backfill")
    db.sql(CREATE_STAGE)
    for row in rows:
        db.sql(
            "INSERT INTO ct_backfill (doctype, name, owner, creation) VALUES (%s, %s, %s, %s)", row
        )
    updated: dict[str, int] = {}
    for doctype, parent in PARENTS:
        updated[parent] = _apply(db, parent, "t.name", doctype)
        for child in CHILDREN[doctype]:
            updated[child] = _apply(db, child, "t.parent", doctype)
    total = sum(updated.values())
    if total:
        db.comment_company(f"CT projection back-fill {load_id}: rows={len(rows)} updated={total}")
    db.commit()
    return {"rows": len(rows), "updated": updated}


def _frappe() -> Any:
    import frappe

    return frappe


class FrappeDb:
    """The Db gateway over frappe. Runs inside the backend container only."""

    def sql(self, query: str, values: Sequence[object] = ()) -> list[tuple[Any, ...]]:
        return list(_frappe().db.sql(query, tuple(values)))

    def comment_company(self, content: str) -> None:
        _frappe().get_doc(
            {
                "doctype": "Comment",
                "comment_type": "Comment",
                "reference_doctype": "Company",
                "reference_name": COMPANY,
                "content": content,
            }
        ).insert(ignore_permissions=True)

    def commit(self) -> None:
        _frappe().db.commit()


def run(input_path: str, out_dir: str) -> dict[str, Any]:
    """The bench entry point of the back-fill stage."""
    load_id, rows = plan_rows(input_path, out_dir)
    return execute(FrappeDb(), rows, load_id)
