"""Reader for the projection input file (task 3.18, spec section 7.3).

Pure: no frappe import, so the host tests and the ERPNext side share one parser. One JSON object per
line. Money and quantities are decimal strings (never JSON numbers). Times are naive UTC
`YYYY-MM-DDTHH:MM:SS.ffffff`; dates are `YYYY-MM-DD`. Line 1 is `meta`; then every `user`,
`supplier` and `item` (each type sorted by key); then the documents ordered by
`(ts, RANK, key)`, with `RANK` po < gr < inv < pay.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

RANK: dict[str, int] = {"po": 0, "gr": 1, "inv": 2, "pay": 3}
MASTER_ORDER: dict[str, int] = {"user": 1, "supplier": 2, "item": 3}
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class InputError(Exception):
    """A line of the projection input is malformed or out of order."""

    def __init__(self, line_no: int, reason: str) -> None:
        super().__init__(f"line {line_no}: {reason}")
        self.line_no = line_no
        self.reason = reason


@dataclass(frozen=True)
class Meta:
    line_no: int
    version: int
    company: str
    abbr: str
    cutover: date
    load_id: str
    sample_sha256: str
    counts: Mapping[str, int]


@dataclass(frozen=True)
class User:
    line_no: int
    key: str
    email: str
    full_name: str


@dataclass(frozen=True)
class Supplier:
    line_no: int
    key: str
    code: str
    name: str


@dataclass(frozen=True)
class Item:
    line_no: int
    key: str
    code: str
    name: str


@dataclass(frozen=True)
class POItem:
    key: str
    item: str
    qty: Decimal
    rate: Decimal
    amount: Decimal
    schedule_date: date


@dataclass(frozen=True)
class PurchaseOrder:
    line_no: int
    key: str
    ts: datetime
    date: date
    supplier: str
    owner: str
    grand_total: Decimal
    items: tuple[POItem, ...]


@dataclass(frozen=True)
class GoodsReceipt:
    line_no: int
    key: str
    ts: datetime
    po: str
    poi: str
    qty: Decimal
    rate: Decimal
    owner: str


@dataclass(frozen=True)
class Invoice:
    line_no: int
    key: str
    ts: datetime
    po: str | None
    poi: str | None
    supplier: str
    bill_no: str
    qty: Decimal
    rate: Decimal
    amount: Decimal
    due_date: date
    on_hold: bool
    hold_comment: str | None
    owner: str


@dataclass(frozen=True)
class Payment:
    line_no: int
    key: str
    ts: datetime
    inv: str
    amount: Decimal
    owner: str


Record = Meta | User | Supplier | Item | PurchaseOrder | GoodsReceipt | Invoice | Payment

_FIELDS: dict[str, frozenset[str]] = {
    "meta": frozenset(
        {"t", "version", "company", "abbr", "cutover", "load_id", "sample_sha256", "counts"}
    ),
    "user": frozenset({"t", "key", "email", "full_name"}),
    "supplier": frozenset({"t", "key", "code", "name"}),
    "item": frozenset({"t", "key", "code", "name"}),
    "po": frozenset({"t", "key", "ts", "date", "supplier", "owner", "grand_total", "items"}),
    "gr": frozenset({"t", "key", "ts", "po", "poi", "qty", "rate", "owner"}),
    "inv": frozenset(
        {
            "t",
            "key",
            "ts",
            "po",
            "poi",
            "supplier",
            "bill_no",
            "qty",
            "rate",
            "amount",
            "due_date",
            "on_hold",
            "hold_comment",
            "owner",
        }
    ),
    "pay": frozenset({"t", "key", "ts", "inv", "amount", "owner"}),
}
_PO_ITEM_FIELDS = frozenset({"key", "item", "qty", "rate", "amount", "schedule_date"})
_ITEM_NAME_MAX = 140


class _Check:
    """Field checks for one line; every failure is an InputError with the line number."""

    def __init__(self, line_no: int, obj: Mapping[str, Any]) -> None:
        self.line_no = line_no
        self.obj = obj

    def fail(self, reason: str) -> InputError:
        return InputError(self.line_no, reason)

    def text(self, name: str) -> str:
        value = self.obj[name]
        if not isinstance(value, str) or not value.strip():
            raise self.fail(f"{name} must be a non-empty string")
        return value

    def optional_text(self, name: str) -> str | None:
        value = self.obj[name]
        if value is None:
            return None
        if not isinstance(value, str):
            raise self.fail(f"{name} must be a string or null")
        return value

    def money(self, name: str) -> Decimal:
        value = self.obj[name]
        if not isinstance(value, str):
            raise self.fail(f"{name} must be a decimal string, not {type(value).__name__}")
        try:
            number = Decimal(value)
        except InvalidOperation as exc:
            raise self.fail(f"{name} is not a decimal: {value!r}") from exc
        if not number.is_finite():
            raise self.fail(f"{name} must be finite")
        return number

    def day(self, name: str) -> date:
        value = self.obj[name]
        if not isinstance(value, str) or not _DATE_RE.match(value):
            raise self.fail(f"{name} must be YYYY-MM-DD")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise self.fail(f"{name} is not a date: {value!r}") from exc

    def stamp(self, name: str) -> datetime:
        value = self.obj[name]
        if not isinstance(value, str) or not _TS_RE.match(value):
            raise self.fail(f"{name} must be naive UTC YYYY-MM-DDTHH:MM:SS.ffffff")
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f")
        except ValueError as exc:
            raise self.fail(f"{name} is not a timestamp: {value!r}") from exc

    def flag(self, name: str) -> bool:
        value = self.obj[name]
        if not isinstance(value, bool):
            raise self.fail(f"{name} must be true or false")
        return value

    def whole(self, name: str) -> int:
        value = self.obj[name]
        if not isinstance(value, int) or isinstance(value, bool):
            raise self.fail(f"{name} must be an integer")
        return value


def _parse_po_items(check: _Check, raw: Any) -> tuple[POItem, ...]:
    if not isinstance(raw, list) or not raw:
        raise check.fail("items must be a non-empty list")
    items: list[POItem] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise check.fail("each PO item must be an object")
        if set(entry) != _PO_ITEM_FIELDS:
            unknown = sorted(set(entry) - _PO_ITEM_FIELDS)
            missing = sorted(_PO_ITEM_FIELDS - set(entry))
            raise check.fail(f"PO item fields: unknown {unknown}, missing {missing}")
        sub = _Check(check.line_no, entry)
        items.append(
            POItem(
                key=sub.text("key"),
                item=sub.text("item"),
                qty=sub.money("qty"),
                rate=sub.money("rate"),
                amount=sub.money("amount"),
                schedule_date=sub.day("schedule_date"),
            )
        )
    return tuple(items)


def _build(line_no: int, obj: dict[str, Any]) -> Record:
    kind = obj["t"]
    check = _Check(line_no, obj)
    if kind == "meta":
        return Meta(
            line_no=line_no,
            version=check.whole("version"),
            company=check.text("company"),
            abbr=check.text("abbr"),
            cutover=check.day("cutover"),
            load_id=check.text("load_id"),
            sample_sha256=check.text("sample_sha256"),
            counts=_counts(check),
        )
    if kind == "user":
        return User(line_no, check.text("key"), check.text("email"), check.text("full_name"))
    if kind == "supplier":
        return Supplier(line_no, check.text("key"), check.text("code"), check.text("name"))
    if kind == "item":
        name = check.text("name")
        if len(name) > _ITEM_NAME_MAX:
            raise check.fail(f"name longer than {_ITEM_NAME_MAX} characters")
        return Item(line_no, check.text("key"), check.text("code"), name)
    if kind == "po":
        return PurchaseOrder(
            line_no=line_no,
            key=check.text("key"),
            ts=check.stamp("ts"),
            date=check.day("date"),
            supplier=check.text("supplier"),
            owner=check.text("owner"),
            grand_total=check.money("grand_total"),
            items=_parse_po_items(check, obj["items"]),
        )
    if kind == "gr":
        return GoodsReceipt(
            line_no=line_no,
            key=check.text("key"),
            ts=check.stamp("ts"),
            po=check.text("po"),
            poi=check.text("poi"),
            qty=check.money("qty"),
            rate=check.money("rate"),
            owner=check.text("owner"),
        )
    if kind == "inv":
        po = check.optional_text("po")
        poi = check.optional_text("poi")
        if po is None and poi is not None:
            raise check.fail("an invoice without a PO link must have poi null (R4)")
        if po is not None and poi is None:
            raise check.fail("an invoice with a PO link needs poi")
        return Invoice(
            line_no=line_no,
            key=check.text("key"),
            ts=check.stamp("ts"),
            po=po,
            poi=poi,
            supplier=check.text("supplier"),
            bill_no=check.text("bill_no"),
            qty=check.money("qty"),
            rate=check.money("rate"),
            amount=check.money("amount"),
            due_date=check.day("due_date"),
            on_hold=check.flag("on_hold"),
            hold_comment=check.optional_text("hold_comment"),
            owner=check.text("owner"),
        )
    if kind == "pay":
        return Payment(
            line_no=line_no,
            key=check.text("key"),
            ts=check.stamp("ts"),
            inv=check.text("inv"),
            amount=check.money("amount"),
            owner=check.text("owner"),
        )
    raise check.fail(f"unknown record type {kind!r}")


def _counts(check: _Check) -> Mapping[str, int]:
    raw = check.obj["counts"]
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
        for k, v in raw.items()
    ):
        raise check.fail("counts must map names to integers")
    return dict(raw)


def _parse(line_no: int, text: str) -> dict[str, Any]:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(line_no, f"invalid JSON: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise InputError(line_no, "each line must be a JSON object")
    kind = obj.get("t")
    if kind not in _FIELDS:
        raise InputError(line_no, f"unknown record type {kind!r}")
    unknown = sorted(set(obj) - _FIELDS[kind])
    if unknown:
        raise InputError(line_no, f"unknown field(s) for {kind}: {', '.join(unknown)}")
    missing = sorted(_FIELDS[kind] - set(obj))
    if missing:
        raise InputError(line_no, f"missing field(s) for {kind}: {', '.join(missing)}")
    return obj


def read(path: str | Path) -> Iterator[Record]:
    """Yield the records of the input file in order; raise InputError on the first bad line."""
    last_master: tuple[int, str] = (0, "")
    last_doc: tuple[datetime, int, str] | None = None
    seen_meta = False
    with Path(path).open(encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            text = raw_line.rstrip("\n")
            if not text:
                raise InputError(line_no, "blank line")
            obj = _parse(line_no, text)
            kind = str(obj["t"])
            if line_no == 1 and kind != "meta":
                raise InputError(1, "line 1 must be the meta record")
            if kind == "meta":
                if line_no != 1:
                    raise InputError(line_no, "meta must be on line 1 only")
                seen_meta = True
                yield _build(line_no, obj)
                continue
            if kind in MASTER_ORDER:
                phase = MASTER_ORDER[kind]
                key = obj["key"]
                if not isinstance(key, str):
                    raise InputError(line_no, "key must be a string")
                if last_doc is not None:
                    raise InputError(line_no, f"{kind} after a document breaks the order")
                if (phase, key) <= last_master:
                    raise InputError(line_no, f"{kind} {key!r} breaks the order (type, then key)")
                last_master = (phase, key)
                yield _build(line_no, obj)
                continue
            if kind in RANK:
                if not seen_meta:
                    raise InputError(line_no, "meta record missing before documents")
                ts = _Check(line_no, obj).stamp("ts")
                doc_key = (ts, RANK[kind], str(obj["key"]))
                if last_doc is not None and doc_key <= last_doc:
                    raise InputError(line_no, "document breaks the (ts, rank, key) order")
                last_doc = doc_key
                yield _build(line_no, obj)
                continue
            raise InputError(line_no, f"unknown record type {kind!r}")  # pragma: no cover
