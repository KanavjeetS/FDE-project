"""The bridge slice: which ont rows reach open-foundry (Phase 3, task 3.16; spec 6.1; ADR-6).

The slice is the sampled purchase orders (data/work/sample.jsonl, checked against its sidecar) with
their items, requisitions, receipts, invoices and payments, plus every supplier, legal entity,
employee, email and organization. Fixture rows (_src_system = 'fixture') are never in it.

SLICE_WHERE holds one predicate per bridged table. Each binds only the PO list as %(po)s, and the
reader adds the fixture guard. The predicates are constants of this module; no value is formatted
into them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Final

DEFAULT_SLICE_PATH: Final[Path] = (
    Path(__file__).resolve().parents[4] / "data" / "work" / "sample.jsonl"
)
SHA_SUFFIX: Final[str] = ".sha256"
FIXTURE_GUARD: Final[str] = "_src_system <> 'fixture'"

_PO_ITEMS: Final[str] = "SELECT id FROM ont.po_item WHERE purchase_order_id = ANY(%(po)s)"
_INVOICES: Final[str] = f"SELECT id FROM ont.invoice WHERE po_item_id IN ({_PO_ITEMS})"  # noqa: S608 - fixed text
_EXCEPTIONS_IN: Final[str] = (
    "(invoice_id IS NULL OR invoice_id IN ("
    + _INVOICES
    + ")) AND (po_item_id IS NULL OR po_item_id IN ("
    + _PO_ITEMS
    + ")) AND (purchase_order_id IS NULL OR purchase_order_id = ANY(%(po)s)) "
    "AND num_nonnulls(invoice_id, po_item_id, purchase_order_id, supplier_id) >= 1"
)

SLICE_WHERE: Final[Mapping[str, str]] = {
    "organization": "true",
    "legal_entity": "true",
    "supplier": "true",
    "employee": "true",
    "email": "true",
    "purchase_order": "id = ANY(%(po)s)",
    "po_item": "purchase_order_id = ANY(%(po)s)",
    "material": "id IN (SELECT material_id FROM ont.po_item WHERE purchase_order_id = ANY(%(po)s))",
    "purchase_requisition": f"po_item_id IN ({_PO_ITEMS})",
    "goods_receipt": f"po_item_id IN ({_PO_ITEMS})",
    "invoice": f"po_item_id IN ({_PO_ITEMS})",
    "payment": f"invoice_id IN ({_INVOICES})",
    "exception": _EXCEPTIONS_IN,
    "action": (
        f"(invoice_id IS NULL OR invoice_id IN ({_INVOICES})) "  # noqa: S608 - fixed text
        "AND (purchase_order_id IS NULL OR purchase_order_id = ANY(%(po)s)) "
        "AND (exception_id IS NULL OR exception_id IN "
        f"(SELECT id FROM ont.exception WHERE {_EXCEPTIONS_IN}))"
    ),
}


class SliceError(RuntimeError):
    """The slice cannot be used (exit 2). The message names the file, never a value."""


@dataclass(frozen=True)
class Slice:
    po_keys: tuple[str, ...]  # sorted


def load_slice(path: Path, sha_path: Path) -> Slice:
    """The PO keys of the sample; a changed, empty or unsidecared file is refused."""
    try:
        raw = path.read_bytes()
        sha_text = sha_path.read_text(encoding="utf-8")
    except OSError:
        raise SliceError(f"cannot read {path.name} or its sha256 sidecar") from None
    words = sha_text.split()
    if not words or words[0] != hashlib.sha256(raw).hexdigest():
        raise SliceError(f"{path.name} does not match its sha256 sidecar")
    keys: set[str] = set()
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise SliceError(f"{path.name} has a line that is not JSON") from None
        po = record.get("po") if isinstance(record, dict) else None
        if not isinstance(po, str) or not po:
            raise SliceError(f"{path.name} has a line without a po key")
        keys.add(po)
    if not keys:
        raise SliceError(f"{path.name} holds no purchase orders")
    return Slice(po_keys=tuple(sorted(keys)))


def within_slice(
    pairs: Iterable[tuple[str, str]], targets: Set[str]
) -> tuple[list[tuple[str, str]], int]:
    """The (from, to) pairs whose target is in the slice, and how many were dropped (expected 0)."""
    materialized = list(pairs)
    kept = [pair for pair in materialized if pair[1] in targets]
    return kept, len(materialized) - len(kept)
