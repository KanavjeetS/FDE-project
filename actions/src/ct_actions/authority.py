"""Authority matrix of the action service (PHASE_5_PLAN A4, DESIGN section 7). Pure, no database.

Who may do what, decided from the persons table (`ops.action_authority` in the database, seeded
from `actions/config/authority.json`). Roles come from that table, never from free text.

Terms used by `check`:
- `actor`: the person the action runs for. Its roles are checked for every action. The assistant
  and the system are not persons and hold no role.
- `approver`: the person recorded as approving. For approve_PO, hold_PO and release it must be the
  actor. For supplier_query it is the person who approved the draft; close_query does not need one.
- `requester`: the person who raised the PO. Used for segregation of duties on approve_PO only.
- `second_approver`: a second, distinct AP_MANAGER, required for a release above
  `SECOND_APPROVAL_OVER_EUR` (strictly over, so exactly 10,000.00 needs no second approver).

Every refusal reason is a fixed `Reason` code; no reason text contains input.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

SECOND_APPROVAL_OVER_EUR: Final = Decimal("10000")
# Names that are never a person, whatever the table says (case-insensitive).
NON_PERSON_NAMES: Final = frozenset({"", "assistant", "system"})


class Role(StrEnum):
    AP_CLERK = "AP_CLERK"
    AP_MANAGER = "AP_MANAGER"
    BUYER = "BUYER"
    APPROVER = "APPROVER"


class ActionType(StrEnum):
    HOLD_INVOICE = "hold_invoice"
    RELEASE_INVOICE = "release_invoice"
    RAISE_PO = "raise_po"
    APPROVE_PO = "approve_po"
    SUPPLIER_QUERY = "supplier_query"
    # Compensating undo of the three actions above (task 5.4b): same double check as their origin.
    DELETE_DRAFT_PO = "delete_draft_po"
    HOLD_PO = "hold_po"
    CLOSE_QUERY = "close_query"


class Reason(StrEnum):
    ALLOWED = "allowed"
    UNKNOWN_ACTION = "unknown_action"
    INVALID_AMOUNT = "invalid_amount"
    NOT_A_PERSON = "not_a_person"
    UNKNOWN_PERSON = "unknown_person"
    DISABLED_PERSON = "disabled_person"
    ROLE_MISSING = "role_missing"
    APPROVER_NOT_ACTOR = "approver_not_actor"
    REQUESTER_MISSING = "requester_missing"
    REQUESTER_APPROVES_OWN = "requester_approves_own"
    LIMIT_BELOW_TOTAL = "limit_below_total"
    SECOND_APPROVER_MISSING = "second_approver_missing"
    SECOND_APPROVER_SAME_PERSON = "second_approver_same_person"
    SECOND_APPROVER_INVALID = "second_approver_invalid"
    DRAFT_NOT_APPROVED_BY_PERSON = "draft_not_approved_by_person"


@dataclass(frozen=True)
class Person:
    name: str
    roles: frozenset[Role]
    limit_eur: Decimal
    enabled: bool


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: Reason


def load_persons(raw: Mapping[str, Any]) -> dict[str, Person]:
    """Build the persons table from a dict shaped like actions/config/authority.json.

    Shapes: {"users": [{"user_code": ..., "roles": [...], "limit_eur": ..., "enabled": bool}]} (the
    file) or {"persons": {name: {...}}}.
    Anything else is refused, so a bad file fails closed.
    """
    persons = raw.get("persons")
    users = raw.get("users")
    if isinstance(users, list):
        persons = {}
        for entry in users:
            if not isinstance(entry, Mapping) or not isinstance(entry.get("user_code"), str):
                raise ValueError("each user needs a user_code")
            persons[entry["user_code"]] = entry
    if not isinstance(persons, Mapping):
        raise ValueError("authority document needs a 'persons' mapping or a 'users' list")
    table: dict[str, Person] = {}
    for name, spec in persons.items():
        if not isinstance(name, str) or not name or not isinstance(spec, Mapping):
            raise ValueError("each person needs a non-empty name and a mapping")
        table[name] = Person(
            name=name,
            roles=_roles(spec, name),
            limit_eur=_limit(spec, name),
            enabled=_enabled(spec, name),
        )
    return table


def _roles(spec: Mapping[str, Any], name: str) -> frozenset[Role]:
    raw_roles = _field(spec, "roles", name)
    if not isinstance(raw_roles, list | tuple):
        raise ValueError(f"roles of {name} must be a list")
    roles: set[Role] = set()
    for value in raw_roles:
        try:
            roles.add(Role(value))
        except ValueError as exc:
            raise ValueError(f"unknown role for {name}") from exc
    return frozenset(roles)


def _limit(spec: Mapping[str, Any], name: str) -> Decimal:
    raw = _field(spec, "limit_eur", name)
    if isinstance(raw, bool) or not isinstance(raw, str | int):
        raise ValueError(f"limit_eur of {name} must be a number or a string")
    try:
        value = Decimal(str(raw))
    except ArithmeticError as exc:
        raise ValueError(f"limit_eur of {name} is not a number") from exc
    if not value.is_finite() or value < 0:
        raise ValueError(f"limit_eur of {name} must be finite and not negative")
    return value


def _enabled(spec: Mapping[str, Any], name: str) -> bool:
    raw = _field(spec, "enabled", name)
    if not isinstance(raw, bool):
        raise ValueError(f"enabled of {name} must be a boolean")
    return raw


def _field(spec: Mapping[str, Any], key: str, name: str) -> object:
    if key not in spec:
        raise ValueError(f"person {name} is missing {key}")
    return spec[key]


def check(
    action_type: str,
    actor: str,
    approver: str | None,
    requester: str | None,
    target_total_eur: Decimal,
    authority_table: Mapping[str, Person],
    second_approver: str | None = None,
    *,
    second_approval_over_eur: Decimal = SECOND_APPROVAL_OVER_EUR,
    is_undo: bool = False,
) -> Decision:
    """Decide whether `actor` may run `action_type` on a target of `target_total_eur`.

    `is_undo` marks a compensating action (an undo, lead decision B). An undo is a reversal by a
    person who holds the role, so the requester rules of approve_PO (REQUESTER_MISSING,
    REQUESTER_APPROVES_OWN) do not apply to it. Role, limit, enabled and actor==approver still do.
    """
    try:
        action = ActionType(action_type)
    except ValueError:
        return _refuse(Reason.UNKNOWN_ACTION)
    if not _is_valid_amount(target_total_eur):
        return _refuse(Reason.INVALID_AMOUNT)
    found = _actor(actor, authority_table)
    if isinstance(found, Reason):
        return _refuse(found)
    person = found

    if action is ActionType.HOLD_INVOICE:
        return _hold(person)
    if action is ActionType.RELEASE_INVOICE:
        return _release(
            person,
            approver,
            target_total_eur,
            second_approver,
            authority_table,
            second_approval_over_eur,
        )
    if action is ActionType.RAISE_PO:
        return _allow_if(Role.BUYER in person.roles)
    if action is ActionType.APPROVE_PO:
        return _approve_po(person, approver, requester, target_total_eur, is_undo=is_undo)
    if action is ActionType.DELETE_DRAFT_PO:
        return _allow_if(Role.BUYER in person.roles)
    if action is ActionType.HOLD_PO:
        return _hold_po(person, approver, target_total_eur)
    if action is ActionType.CLOSE_QUERY:
        return _close_query(person)
    return _supplier_query(person, approver, authority_table)


def _is_valid_amount(value: Decimal) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and value >= 0


def _actor(actor: str, table: Mapping[str, Person]) -> Person | Reason:
    if actor.strip().lower() in NON_PERSON_NAMES:
        return Reason.NOT_A_PERSON
    person = table.get(actor)
    if person is None:
        return Reason.UNKNOWN_PERSON
    if not person.enabled:
        return Reason.DISABLED_PERSON
    return person


def _enabled_person(name: str | None, table: Mapping[str, Person]) -> Person | None:
    if name is None:
        return None
    person = table.get(name)
    if person is None or not person.enabled:
        return None
    return person


def _hold(person: Person) -> Decision:
    return _allow_if(bool(person.roles & {Role.AP_CLERK, Role.AP_MANAGER}))


def _release(
    person: Person,
    approver: str | None,
    total: Decimal,
    second: str | None,
    table: Mapping[str, Person],
    over: Decimal,
) -> Decision:
    if Role.AP_MANAGER not in person.roles:
        return _refuse(Reason.ROLE_MISSING)
    if approver != person.name:
        return _refuse(Reason.APPROVER_NOT_ACTOR)
    if total <= over:
        return _ALLOW
    if second is None:
        return _refuse(Reason.SECOND_APPROVER_MISSING)
    if second == person.name:
        return _refuse(Reason.SECOND_APPROVER_SAME_PERSON)
    other = _enabled_person(second, table)
    if other is None or Role.AP_MANAGER not in other.roles:
        return _refuse(Reason.SECOND_APPROVER_INVALID)
    return _ALLOW


def _approve_po(
    person: Person,
    approver: str | None,
    requester: str | None,
    total: Decimal,
    *,
    is_undo: bool = False,
) -> Decision:
    if Role.APPROVER not in person.roles:
        return _refuse(Reason.ROLE_MISSING)
    if approver != person.name:
        return _refuse(Reason.APPROVER_NOT_ACTOR)
    if not is_undo:
        # Segregation of duties: an undo of an approval is a reversal, not a new approval.
        if not requester:
            return _refuse(Reason.REQUESTER_MISSING)
        if requester == person.name:
            return _refuse(Reason.REQUESTER_APPROVES_OWN)
    if person.limit_eur < total:
        return _refuse(Reason.LIMIT_BELOW_TOTAL)
    return _ALLOW


def _hold_po(person: Person, approver: str | None, total: Decimal) -> Decision:
    # A cancel or On Hold. The requester rule of approve_PO does not apply here.
    if Role.APPROVER not in person.roles:
        return _refuse(Reason.ROLE_MISSING)
    if approver != person.name:
        return _refuse(Reason.APPROVER_NOT_ACTOR)
    if person.limit_eur < total:
        return _refuse(Reason.LIMIT_BELOW_TOTAL)
    return _ALLOW


def _supplier_query(person: Person, approver: str | None, table: Mapping[str, Person]) -> Decision:
    if not person.roles & {Role.BUYER, Role.AP_CLERK}:
        return _refuse(Reason.ROLE_MISSING)
    if _enabled_person(approver, table) is None:
        return _refuse(Reason.DRAFT_NOT_APPROVED_BY_PERSON)
    return _ALLOW


def _close_query(person: Person) -> Decision:
    # Like supplier_query, but without the draft-approved-by rule.
    return _allow_if(bool(person.roles & {Role.BUYER, Role.AP_CLERK}))


def _allow_if(condition: bool) -> Decision:
    return _ALLOW if condition else _refuse(Reason.ROLE_MISSING)


def _refuse(reason: Reason) -> Decision:
    return Decision(allowed=False, reason=reason)


_ALLOW: Final = Decision(allowed=True, reason=Reason.ALLOWED)
