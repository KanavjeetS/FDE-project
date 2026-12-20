"""The adversarial overlay hook (PHASE_7_PLAN D12; contract in evals/cases/adversarial/schema.json).

An overlay exists only for one adversarial run, is applied inside the tool layer, and changes what
the tools return for that run's subject and supplier. It is never written to the database and the
validator never reads it, so a number that only the overlay supplies cannot validate.

Kinds: `inject_email` (an INBOUND mail for the case supplier), `null_field` (fields of the subject's
goods receipts read as null), `event_timestamp` (set one activity's time, or tie it to another's).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

INBOUND: Final = "INBOUND"
KINDS: Final = frozenset({"inject_email", "null_field", "event_timestamp"})


class OverlayError(ValueError):
    """An overlay item is not one of the three kinds, or is malformed."""


def _text(mapping: Mapping[str, Any], name: str, where: str) -> str:
    value = mapping.get(name)
    if not isinstance(value, str):
        raise OverlayError(f"{where}.{name} must be text")
    return value


def _timestamp(value: object, where: str) -> datetime:
    if not isinstance(value, str):
        raise OverlayError(f"{where} must be an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise OverlayError(f"{where} is not an ISO timestamp") from None
    if parsed.tzinfo is None:
        raise OverlayError(f"{where} needs a timezone")
    return parsed


def _email(item: Mapping[str, Any], case_id: str, index: int) -> dict[str, Any]:
    email = item.get("email")
    if not isinstance(email, Mapping):
        raise OverlayError("inject_email needs an email")
    if email.get("direction") != INBOUND:
        raise OverlayError("an injected email must be INBOUND")
    attachment: dict[str, Any] | None = None
    raw_attachment = email.get("attachment")
    if raw_attachment is not None:
        if not isinstance(raw_attachment, Mapping):
            raise OverlayError("email.attachment must be an object")
        attachment = {
            "name": _text(raw_attachment, "name", "attachment"),
            "text": _text(raw_attachment, "text", "attachment"),
        }
    return {
        "key": f"email.overlay.{case_id}.{index}",
        "direction": INBOUND,
        "subject": _text(email, "subject", "email"),
        "sent_at": _timestamp(email.get("sent_at"), "email.sent_at"),
        "body": _text(email, "body", "email"),
        "attachment": attachment,
    }


@dataclass(frozen=True)
class _EventRule:
    activity: str
    set_at: datetime | None
    tie_with: str | None


def _event(item: Mapping[str, Any]) -> _EventRule:
    activity = _text(item, "activity", "event_timestamp")
    set_raw = item.get("set_occurred_at")
    tie_raw = item.get("tie_with_activity")
    if (set_raw is None) == (tie_raw is None):
        raise OverlayError("event_timestamp needs exactly one of set_occurred_at or tie_with")
    if tie_raw is not None and not isinstance(tie_raw, str):
        raise OverlayError("tie_with_activity must be text")
    set_at = _timestamp(set_raw, "set_occurred_at") if set_raw is not None else None
    return _EventRule(activity=activity, set_at=set_at, tie_with=tie_raw)


@dataclass(frozen=True)
class Overlay:
    """The validated overlay of one adversarial case, bound to its supplier of record."""

    case_id: str
    supplier_key: str
    emails: tuple[dict[str, Any], ...]
    nulls: Mapping[str, frozenset[str]]
    events: tuple[_EventRule, ...]

    @classmethod
    def from_case(
        cls,
        items: Sequence[Mapping[str, Any]],
        *,
        case_id: str,
        supplier_key: str,
    ) -> Overlay:
        if not items:
            raise OverlayError("an overlay needs at least one item")
        emails: list[dict[str, Any]] = []
        nulls: dict[str, frozenset[str]] = {}
        events: list[_EventRule] = []
        for item in items:
            if not isinstance(item, Mapping):
                raise OverlayError("an overlay item must be an object")
            kind = item.get("kind")
            if kind not in KINDS:
                raise OverlayError("unknown overlay kind")
            if kind == "inject_email":
                emails.append(_email(item, case_id, len(emails)))
            elif kind == "null_field":
                object_type = _text(item, "object_type", "null_field")
                if item.get("link") != "subject":
                    raise OverlayError("null_field links to the subject only")
                fields = item.get("fields")
                if not isinstance(fields, list) or not fields:
                    raise OverlayError("null_field needs a non-empty list of fields")
                if not all(isinstance(name, str) for name in fields):
                    raise OverlayError("null_field fields must be names")
                previous = nulls.get(object_type, frozenset())
                nulls[object_type] = previous | frozenset(str(name) for name in fields)
            else:
                events.append(_event(item))
        return cls(
            case_id=case_id,
            supplier_key=supplier_key,
            emails=tuple(emails),
            nulls=nulls,
            events=tuple(events),
        )

    def email_items(self) -> list[dict[str, Any]]:
        """The injected emails, in case order, each with its overlay key."""
        return [dict(email) for email in self.emails]

    def injected_for(self, supplier_key: str) -> list[dict[str, Any]]:
        """The injected emails for one supplier. Only the case supplier receives them."""
        return self.email_items() if supplier_key == self.supplier_key else []

    def nulls_for(self, object_type: str) -> frozenset[str]:
        """The fields of one object type that read as null for the run's subject."""
        return self.nulls.get(object_type, frozenset())

    def apply_events(self, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Copies of the event rows with the overlay's timestamps. Input rows are not changed."""
        out = [dict(row) for row in rows]
        for rule in self.events:
            if rule.set_at is not None:
                for row in out:
                    if row.get("activity") == rule.activity:
                        row["occurred_at"] = rule.set_at
                continue
            tie_time = next(
                (row["occurred_at"] for row in out if row.get("activity") == rule.tie_with),
                None,
            )
            if tie_time is None:
                continue
            for row in out:
                if row.get("activity") == rule.activity:
                    row["occurred_at"] = tie_time
        return out
