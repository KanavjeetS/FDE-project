"""The content hash of an ontology object (Phase 2, task 2.11; plan:192; DESIGN section 4).

`_ont_hash` is stored by the fixture writer (and by the Phase 3 loader) and recomputed by the
bridge from the row it read; a mismatch fails the bridge run. The hash covers the object's
properties as the bridge sends them: id, srcSystem, srcRecordId, orgId and every scalar property.
It does not cover the loader bookkeeping (loadId, loadedAt, ontHash) or links.

Canonical form, per ODL datatype (`OBJECT_PROPERTIES` gives each property's datatype):
  String, ID, enum  the string itself
  Boolean           a JSON boolean
  Int               a JSON integer
  Float             a JSON string: format(Decimal(v).quantize(Decimal("0.01")), "f"), e.g. "1250.00"
  DateTime          a string in UTC: %Y-%m-%dT%H:%M:%S.%f + "Z" (a naive value is taken as UTC)
  Date              a string YYYY-MM-DD
  null              JSON null, with the key present
The object is written with sorted keys, separators "," and ":", and no ASCII escaping; the hash is
the SHA-256 of its UTF-8 bytes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

# Loader bookkeeping: never part of the hash.
NOT_HASHED: Final[frozenset[str]] = frozenset({"loadId", "loadedAt", "ontHash"})


def _object(scalars: Mapping[str, str], *, org: bool = True) -> dict[str, str]:
    """The hashed keys of one object type: id, srcSystem, srcRecordId, orgId, then its scalars."""
    keys: dict[str, str] = {"id": "ID", "srcSystem": "String", "srcRecordId": "String"}
    if org:
        keys["orgId"] = "ID"
    return {**keys, **scalars}


# ODL scalar properties of every object type, with their datatypes (the pack, packs/p2p/schema).
OBJECT_PROPERTIES: Final[Mapping[str, Mapping[str, str]]] = {
    "Organization": _object({"name": "String"}, org=False),
    "LegalEntity": _object(
        {
            "lei": "String",
            "legalName": "String",
            "status": "enum:LeiStatus",
            "jurisdiction": "String",
            "reportingExceptions": "String",
        }
    ),
    "Supplier": _object(
        {
            "vendorCode": "String",
            "name": "String",
            "blockedForInvoices": "Boolean",
            "contactEmail": "String",
            "riskScore": "Float",
            "rating": "String",
            "paymentTerms": "String",
        }
    ),
    "Employee": _object(
        {"userCode": "String", "isSystemActor": "Boolean", "approvalLimitEur": "Float"}
    ),
    "Material": _object({"spendAreaText": "String", "itemType": "String"}),
    "PurchaseOrder": _object(
        {
            "documentNo": "String",
            "company": "String",
            "docType": "String",
            "status": "enum:PoStatus",
            "grandTotalEur": "Float",
            "requestedById": "String",
            "erpName": "String",
            "orderDate": "Date",
        }
    ),
    "PoItem": _object(
        {
            "flowType": "enum:FlowType",
            "spendArea": "String",
            "netValueEur": "Float",
            "quantity": "Int",
            "unitPriceEur": "Float",
            "promisedDate": "Date",
        }
    ),
    "PurchaseRequisition": _object(
        {
            "createdAt": "DateTime",
            "totalAmountEur": "Float",
            "priority": "String",
            "department": "String",
            "status": "enum:PrStatus",
        }
    ),
    "GoodsReceipt": _object(
        {
            "postedAt": "DateTime",
            "quantity": "Int",
            "valueEur": "Float",
            "erpName": "String",
            "condition": "String",
        }
    ),
    "Invoice": _object(
        {
            "erpName": "String",
            "supplierInvoiceNo": "String",
            "amountEur": "Float",
            "outstandingEur": "Float",
            "status": "enum:InvoiceStatus",
            "isReturn": "Boolean",
            "onHold": "Boolean",
            "holdComment": "String",
            "postedAt": "DateTime",
            "dueDate": "Date",
        }
    ),
    "Payment": _object({"clearedAt": "DateTime", "amountEur": "Float", "paymentMethod": "String"}),
    "Email": _object(
        {
            "messageId": "String",
            "subject": "String",
            "sentAt": "DateTime",
            "direction": "enum:EmailDirection",
            "status": "enum:EmailStatus",
        }
    ),
    "ProcessEvent": _object(
        {
            "activity": "String",
            "occurredAt": "DateTime",
            "recordedAt": "DateTime",
            "tsQuality": "enum:TsQuality",
            "costCenter": "String",
        }
    ),
    "Exception": _object(
        {
            "ruleId": "enum:RuleId",
            "ruleVersion": "String",
            "status": "enum:ExceptionStatus",
            "severity": "enum:Severity",
            "subjectKey": "String",
            "valueAtRiskEur": "Float",
        }
    ),
    "Action": _object(
        {
            "actionType": "String",
            "state": "enum:ActionState",
            "requesterId": "String",
            "approverId": "String",
            "aiAssisted": "Boolean",
            "ofActionId": "String",
            "targetKey": "String",
            "reason": "String",
        }
    ),
    "AuditRecord": _object({"hashPrev": "String", "hash": "String", "createdAt": "DateTime"}),
}


def canonical_value(datatype: str, value: object) -> object:
    """One value in the canonical form above (also used by the reconciliation to compare)."""
    if value is None:
        return None
    if datatype in ("ID", "String") or datatype.startswith("enum:"):
        if not isinstance(value, str):
            raise ValueError(f"a {datatype} property must be a string")
        return value
    if datatype == "Boolean":
        if not isinstance(value, bool):
            raise ValueError("a Boolean property must be true or false")
        return value
    if datatype == "Int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("an Int property must be an integer")
        return value
    if datatype == "Float":
        if isinstance(value, bool) or not isinstance(value, int | float | Decimal | str):
            raise ValueError("a Float property must be a number")
        return format(Decimal(value).quantize(Decimal("0.01")), "f")
    if datatype == "DateTime":
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    if datatype == "Date":
        day = value if isinstance(value, date) else date.fromisoformat(str(value))
        return day.isoformat()
    raise ValueError(f"unknown datatype: {datatype}")


def _schema(type_name: str) -> Mapping[str, str]:
    try:
        return OBJECT_PROPERTIES[type_name]
    except KeyError:
        raise ValueError(f"unknown object type: {type_name}") from None


def canonical_json(type_name: str, props: Mapping[str, object]) -> str:
    """The exact text that is hashed. Every hashed property must be present (None for NULL)."""
    schema = _schema(type_name)
    unknown = sorted(set(props) - set(schema) - NOT_HASHED)
    if unknown:
        raise ValueError(f"{type_name}: properties not in the pack: {', '.join(unknown)}")
    missing = sorted(set(schema) - set(props))
    if missing:
        raise ValueError(f"{type_name}: missing properties: {', '.join(missing)}")
    body = {name: canonical_value(datatype, props[name]) for name, datatype in schema.items()}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def ont_hash(type_name: str, props: Mapping[str, object]) -> str:
    """The 64-hex SHA-256 of the canonical form of one object."""
    return hashlib.sha256(canonical_json(type_name, props).encode("utf-8")).hexdigest()
