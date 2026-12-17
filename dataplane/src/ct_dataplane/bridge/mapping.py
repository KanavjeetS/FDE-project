"""The ont -> open-foundry mapping (Phase 2, tasks 2.16 and 2.17; spec section 1, 2.4).

Pure: no I/O. Each ont object row becomes one `upsertObject` operation, each FK value one
`upsertLink` operation. The bridged types, link types and exclusions are code (not configuration);
the tests compare them with the .odl files, provenance.yaml and the compose allowlist.

Write-back rule (spec 2.8, owner decision 2): `hold_back_fields` says which write-back values of an
open-foundry row an action changed, so the bridge must not overwrite them. `differing_fields` is the
comparison that the bridge and the reconciliation share. `SLICE_FILTER` is the Phase 3 seam.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from ct_dataplane.bridge.fixture import hashed_props
from ct_dataplane.bridge.keys import split_key
from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES, canonical_value, ont_hash
from ct_dataplane.bridge.provenance import pascal_case

ROUTE_ID: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,199}")
MAX_STRING_BYTES: Final[int] = 65536
INT32_MIN: Final[int] = -(2**31)
INT32_MAX: Final[int] = 2**31 - 1

# The bridged object tables, in fixture order (parents first). Event and audit tables stay in ont.
BRIDGED_OBJECT_TABLES: Final[tuple[str, ...]] = (
    "organization",
    "legal_entity",
    "supplier",
    "employee",
    "material",
    "purchase_order",
    "po_item",
    "purchase_requisition",
    "goods_receipt",
    "invoice",
    "payment",
    "email",
    "exception",
    "action",
)
BRIDGED_OBJECT_TYPES: Final[tuple[str, ...]] = tuple(pascal_case(t) for t in BRIDGED_OBJECT_TABLES)
TABLE_OF_TYPE: Final[Mapping[str, str]] = {pascal_case(t): t for t in BRIDGED_OBJECT_TABLES}


@dataclass(frozen=True)
class LinkSpec:
    name: str
    table: str  # the "from" table; the FK lives on its row (B28)
    column: str  # the FK column
    from_type: str
    to_type: str
    # A many-to-one link: a re-target replaces the old link (replaceExisting, fork patch 4b).
    many_to_one: bool = True


LINKS: Final[tuple[LinkSpec, ...]] = (
    LinkSpec("ChildOf", "legal_entity", "parent_id", "LegalEntity", "LegalEntity"),
    LinkSpec("IdentifiedAs", "supplier", "legal_entity_id", "Supplier", "LegalEntity"),
    LinkSpec("OrderedFrom", "purchase_order", "supplier_id", "PurchaseOrder", "Supplier"),
    LinkSpec("CreatedBy", "purchase_order", "created_by_id", "PurchaseOrder", "Employee"),
    LinkSpec("ApprovedBy", "purchase_order", "approved_by_id", "PurchaseOrder", "Employee"),
    LinkSpec("HasItem", "po_item", "purchase_order_id", "PoItem", "PurchaseOrder"),
    LinkSpec("OfMaterial", "po_item", "material_id", "PoItem", "Material"),
    LinkSpec(
        "RequisitionFor",
        "purchase_requisition",
        "po_item_id",
        "PurchaseRequisition",
        "PoItem",
        many_to_one=False,
    ),
    LinkSpec(
        "RequisitionBecomes",
        "purchase_requisition",
        "purchase_order_id",
        "PurchaseRequisition",
        "PurchaseOrder",
    ),
    LinkSpec("ReceiptFor", "goods_receipt", "po_item_id", "GoodsReceipt", "PoItem"),
    LinkSpec("InvoiceFor", "invoice", "po_item_id", "Invoice", "PoItem"),
    LinkSpec("BilledBy", "invoice", "supplier_id", "Invoice", "Supplier"),
    LinkSpec("Pays", "payment", "invoice_id", "Payment", "Invoice"),
    LinkSpec("Concerns", "email", "supplier_id", "Email", "Supplier"),
    LinkSpec("FlagsInvoice", "exception", "invoice_id", "Exception", "Invoice"),
    LinkSpec("FlagsPoItem", "exception", "po_item_id", "Exception", "PoItem"),
    LinkSpec("FlagsPurchaseOrder", "exception", "purchase_order_id", "Exception", "PurchaseOrder"),
    LinkSpec("FlagsSupplier", "exception", "supplier_id", "Exception", "Supplier"),
    LinkSpec("Resolves", "action", "exception_id", "Action", "Exception"),
    LinkSpec("ActsOnInvoice", "action", "invoice_id", "Action", "Invoice"),
    LinkSpec("ActsOnPurchaseOrder", "action", "purchase_order_id", "Action", "PurchaseOrder"),
)

EXCLUDED: Final[Mapping[str, str]] = {
    "ProcessEvent": "not in BULK_UPSERT_TYPES (ADR-6: the event history stays in ont)",
    "AuditRecord": "not in BULK_UPSERT_TYPES (ADR-7: the actions hash chain is authoritative)",
    "PerformedBy": "endpoint ProcessEvent is not bridged",
    "Touches": "endpoint ProcessEvent is not bridged",
    "Records": "endpoint AuditRecord is not bridged",
}

# Properties that OF actions change ahead of ont until Phase 5 (spec 2.8, kit K3).
WRITE_BACK: Final[Mapping[str, tuple[str, ...]]] = {
    "Invoice": ("onHold", "holdComment"),
    "PurchaseOrder": ("status",),
}

# The "!" fields of each bridged type (packs/p2p/schema), id excluded; a test checks them.
REQUIRED_PROPERTIES: Final[Mapping[str, frozenset[str]]] = {
    "Organization": frozenset(
        {"name", "srcSystem", "srcRecordId", "loadId", "loadedAt", "ontHash"}
    ),
    "LegalEntity": frozenset(
        {
            "lei",
            "legalName",
            "status",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Supplier": frozenset(
        {
            "vendorCode",
            "name",
            "blockedForInvoices",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Employee": frozenset(
        {
            "userCode",
            "isSystemActor",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Material": frozenset(
        {
            "spendAreaText",
            "itemType",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "PurchaseOrder": frozenset(
        {
            "documentNo",
            "company",
            "docType",
            "status",
            "grandTotalEur",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "PoItem": frozenset(
        {
            "flowType",
            "netValueEur",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "PurchaseRequisition": frozenset(
        {"createdAt", "orgId", "srcSystem", "srcRecordId", "loadId", "loadedAt", "ontHash"}
    ),
    "GoodsReceipt": frozenset(
        {"postedAt", "orgId", "srcSystem", "srcRecordId", "loadId", "loadedAt", "ontHash"}
    ),
    "Invoice": frozenset(
        {
            "amountEur",
            "outstandingEur",
            "status",
            "isReturn",
            "onHold",
            "postedAt",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Payment": frozenset(
        {
            "clearedAt",
            "amountEur",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Email": frozenset(
        {
            "messageId",
            "direction",
            "status",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Exception": frozenset(
        {
            "ruleId",
            "ruleVersion",
            "status",
            "severity",
            "subjectKey",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
    "Action": frozenset(
        {
            "actionType",
            "state",
            "requesterId",
            "aiAssisted",
            "targetKey",
            "orgId",
            "srcSystem",
            "srcRecordId",
            "loadId",
            "loadedAt",
            "ontHash",
        }
    ),
}

# The bookkeeping properties of an object: ODL name, ont column, datatype. Never hashed (B29).
BOOKKEEPING: Final[tuple[tuple[str, str, str], ...]] = (
    ("loadId", "_load_id", "String"),
    ("loadedAt", "_loaded_at", "DateTime"),
    ("ontHash", "_ont_hash", "String"),
)

_FGA_CAMEL_RUN: Final[re.Pattern[str]] = re.compile(r"([A-Z]+)([A-Z][a-z])")
_FGA_CAMEL_EDGE: Final[re.Pattern[str]] = re.compile(r"([a-z\d])([A-Z])")

# Operational slice (spec 2.8): every filter is None until Phase 3 adds one.
SLICE_FILTER: Final[Mapping[str, str | None]] = {table: None for table in BRIDGED_OBJECT_TABLES}


class MappingError(ValueError):
    """A row cannot be sent as it is (exit 4). Carries a code and, when known, the type and field.

    The message names the type, the field and the code only, never a value or a key.
    """

    def __init__(
        self,
        code: str,
        *,
        type_name: str | None = None,
        field: str | None = None,
    ) -> None:
        self.code = code
        self.type_name = type_name
        self.field = field
        where = ".".join(part for part in (type_name, field) if part) or "row"
        super().__init__(f"{where}: {code}")


def to_fga_type(type_name: str) -> str:
    """The FGA object type of a type name (fork rule, B21): PurchaseOrder to purchase_order."""
    return _FGA_CAMEL_EDGE.sub(r"\1_\2", _FGA_CAMEL_RUN.sub(r"\1_\2", type_name)).lower()


# Object type -> FGA object type (B21); the 13 org-scoped ones are every type but Organization.
FGA_TYPE_OF: Final[Mapping[str, str]] = {
    type_name: to_fga_type(type_name) for type_name in BRIDGED_OBJECT_TYPES
}
ORG_TUPLE_FGA_TYPES: Final[tuple[str, ...]] = tuple(
    FGA_TYPE_OF[type_name] for type_name in BRIDGED_OBJECT_TYPES if type_name != "Organization"
)


def check_key(key: object) -> None:
    """A key the route and OpenFGA accept: the B3 pattern and the prefix.source.natural form."""
    if not isinstance(key, str) or ROUTE_ID.fullmatch(key) is None:
        raise MappingError("INVALID_KEY")
    try:
        split_key(key)
    except ValueError:
        raise MappingError("INVALID_KEY") from None


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise MappingError("TYPE")
    if "\x00" in value:
        raise MappingError("VALUE")
    try:
        raw = value.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate
        raise MappingError("VALUE") from None
    if len(raw) > MAX_STRING_BYTES:
        raise MappingError("VALUE")
    return value


def json_value(datatype: str, value: object) -> object:
    """The JSON value of one ont value (spec 1.1). Raises MappingError where the route refuses."""
    if value is None:
        return None
    if datatype in ("String", "ID") or datatype.startswith("enum:"):
        return _text(value)
    if datatype == "Boolean":
        if not isinstance(value, bool):
            raise MappingError("TYPE")
        return value
    if datatype == "Int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise MappingError("TYPE")
        if not INT32_MIN <= value <= INT32_MAX:
            raise MappingError("VALUE")
        return value
    if datatype == "Float":
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
            raise MappingError("TYPE")
        number = float(value)
        if not math.isfinite(number):
            raise MappingError("VALUE")
        return number
    if datatype == "DateTime":
        if not isinstance(value, datetime):
            raise MappingError("TYPE")
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    if datatype == "Date":
        if not isinstance(value, date) or isinstance(value, datetime):
            raise MappingError("TYPE")
        return value.isoformat()
    raise MappingError("DATATYPE")


def _property(type_name: str, name: str, datatype: str, value: object, required: bool) -> object:
    if value is None:
        if required:
            raise MappingError("REQUIRED", type_name=type_name, field=name)
        return None
    try:
        return json_value(datatype, value)
    except MappingError as error:
        raise MappingError(error.code, type_name=type_name, field=name) from None


def object_op(type_name: str, row: Mapping[str, object]) -> dict[str, object]:
    """The upsertObject operation of one ont row (spec 2.4). Checks the key and the hash first."""
    table = TABLE_OF_TYPE.get(type_name)
    if table is None:
        raise MappingError("UNKNOWN_TYPE", type_name=type_name)
    check_key(row.get("id"))
    if "org_id" in row:
        check_key(row["org_id"])
    props = hashed_props(table, row)
    try:
        recomputed = ont_hash(type_name, props)
    except ValueError:
        raise MappingError("VALUE", type_name=type_name) from None
    if recomputed != row.get("_ont_hash"):
        raise MappingError("HASH_MISMATCH", type_name=type_name)

    required = REQUIRED_PROPERTIES[type_name]
    wire: dict[str, object] = {}
    for name, datatype in OBJECT_PROPERTIES[type_name].items():
        if name == "id":
            continue  # the operation's id, not a property (@primary)
        wire[name] = _property(type_name, name, datatype, props.get(name), name in required)
    for name, column, datatype in BOOKKEEPING:
        wire[name] = _property(type_name, name, datatype, row.get(column), name in required)
    return {"op": "upsertObject", "type": type_name, "id": row["id"], "properties": wire}


def link_op(spec: LinkSpec, from_id: str, to_id: str) -> dict[str, object]:
    """The upsertLink operation of one FK value. No id, no properties: the route derives the key.

    A many-to-one link carries replaceExisting, so a re-target is never a 409 (spec 6.2).
    """
    check_key(from_id)
    check_key(to_id)
    op: dict[str, object] = {
        "op": "upsertLink",
        "linkType": spec.name,
        "from": from_id,
        "to": to_id,
    }
    if spec.many_to_one:
        op["replaceExisting"] = True
    return op


def delete_object_op(type_name: str, object_id: str) -> dict[str, object]:
    """The deleteObject operation (fork patch 4b): soft, with its live links cascaded."""
    check_key(object_id)
    return {"op": "deleteObject", "type": type_name, "id": object_id}


def delete_link_op(spec: LinkSpec, from_id: str, to_id: str) -> dict[str, object]:
    """The deleteLink operation of one (from, to) pair: the route derives the link key."""
    check_key(from_id)
    check_key(to_id)
    return {"op": "deleteLink", "linkType": spec.name, "from": from_id, "to": to_id}


def differing_fields(
    type_name: str, ont_props: Mapping[str, object], of_row: Mapping[str, object]
) -> frozenset[str]:
    """The hashed properties whose value differs between ont and open-foundry (canonical form).

    Only properties present in `of_row` are compared (the caller asks for the ones it needs). A
    value that cannot be canonicalised counts as different, so it is reported, never ignored.
    """
    differing: set[str] = set()
    for name, datatype in OBJECT_PROPERTIES[type_name].items():
        if name == "id" or name not in of_row or name not in ont_props:
            continue
        try:
            same = canonical_value(datatype, ont_props[name]) == canonical_value(
                datatype, of_row[name]
            )
        except (ArithmeticError, TypeError, ValueError):
            same = False
        if not same:
            differing.add(name)
    return frozenset(differing)


def hashed_names(type_name: str) -> tuple[str, ...]:
    """The hashed properties of a type, id excluded: what open-foundry returns to hash a row."""
    return tuple(name for name in OBJECT_PROPERTIES[type_name] if name != "id")


def of_row_hash(type_name: str, key: str, of_row: Mapping[str, object]) -> str | None:
    """The ont hash of the open-foundry row's current values; None if they cannot be hashed.

    `of_row` must hold every hashed property (see `hashed_names`); a missing one is None too.
    """
    props: dict[str, object] = {"id": key}
    for name in hashed_names(type_name):
        if name not in of_row:
            return None
        props[name] = of_row[name]
    try:
        return ont_hash(type_name, props)
    except (ArithmeticError, TypeError, ValueError):
        return None


def action_changed(type_name: str, key: str, of_row: Mapping[str, object]) -> bool:
    """True when an action edited the open-foundry row (spec 2.8, owner decision 2).

    An action edits the properties and leaves the stored ontHash alone, so the hash of the current
    values differs from it. A row whose values cannot be hashed counts as changed (the safe side).
    """
    computed = of_row_hash(type_name, key, of_row)
    return computed is None or computed != of_row.get("ontHash")


def hold_back_fields(
    type_name: str,
    key: str,
    ont_props: Mapping[str, object],
    ont_hash: str,
    of_row: Mapping[str, object] | None,
) -> tuple[str, ...]:
    """The write-back fields that hold a row back (spec 2.8, owner decision 2). Empty: send it.

    A row is held back only when all of these hold: its open-foundry copy is live; its stored hash
    differs from the ont hash (otherwise the route reports it unchanged); an action changed the
    open-foundry row (`action_changed`); and a write-back value (Invoice.onHold, holdComment;
    PurchaseOrder.status) differs between ont and open-foundry. A source change in ont that no
    action touched is sent, and so is a first load, which has no copy. `of_row` holds every hashed
    property (the caller reads them all) and the stored ontHash.
    """
    if of_row is None or of_row.get("deleted") is True:
        return ()
    if of_row.get("ontHash") == ont_hash:
        return ()  # the route reports the row unchanged: nothing is overwritten
    if not action_changed(type_name, key, of_row):
        return ()  # no action touched open-foundry: this is a source change, send it
    changed = differing_fields(type_name, ont_props, of_row) & frozenset(
        WRITE_BACK.get(type_name, ())
    )
    return tuple(sorted(changed))
