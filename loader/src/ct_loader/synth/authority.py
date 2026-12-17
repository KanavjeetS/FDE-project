"""Approval authority (Phase 3, task 3.9, generator B5; spec §2.4 row B5).

Every eligible BPI employee gets one role of the authority matrix, and so an approval limit. Each
BPI purchase order gets the approver whose limit covers its total (the lowest such role, skipping
the creator). Roles are seeded draws, so a re-run changes nothing.

Writes: ont.employee.approval_limit_eur (batch and system users keep NULL) and
ont.purchase_order.approved_by_id. approval_limit_eur is part of _ont_hash; approved_by_id is a link
and is compared, not hashed.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Final

import psycopg

from ct_loader.runlog import TableCounts
from ct_loader.synth.common import (
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    draw,
    pick,
    stream,
    weighted,
)
from ct_loader.upsert import hash_row

NAME: Final[str] = "authority"
VERSION: Final[str] = "1"
ROLES: Final[tuple[tuple[str, int], ...]] = (
    ("BUYER", 10_000),
    ("TEAM_LEAD", 50_000),
    ("MANAGER", 250_000),
    ("DIRECTOR", 1_000_000),
    ("EXECUTIVE", 10_000_000),
)
ROLE_WEIGHTS: Final[tuple[tuple[str, Decimal], ...]] = (
    ("BUYER", Decimal("0.50")),
    ("TEAM_LEAD", Decimal("0.25")),
    ("MANAGER", Decimal("0.15")),
    ("DIRECTOR", Decimal("0.07")),
    ("EXECUTIVE", Decimal("0.03")),
)
MIN_PER_ROLE: Final[int] = 3
_LIMITS: Final[dict[str, int]] = dict(ROLES)
_ORDER: Final[dict[str, int]] = {name: index for index, (name, _) in enumerate(ROLES)}

EMPLOYEE_SQL: Final[str] = "SELECT * FROM ont.employee WHERE _src_system = 'bpi' ORDER BY id"
PO_SQL: Final[str] = "SELECT * FROM ont.purchase_order WHERE _src_system = 'bpi' ORDER BY id"


def role_limit(role: str) -> Decimal:
    """The approval limit of a role, as a numeric(18,2) value."""
    return Decimal(f"{_LIMITS[role]}.00")


def is_eligible(user_code: str, *, is_system_actor: bool) -> bool:
    """A human BPI user. System actors and batch users (user_code `batch_*`) keep NULL limits."""
    return not is_system_actor and not user_code.startswith("batch_")


def assign_roles(seed: str, employee_ids: Iterable[str]) -> dict[str, str]:
    """One role per employee by weight, then every role topped up to MIN_PER_ROLE members.

    A role short of members takes the member with the smallest draw(slot=1) from the largest role
    (ties: the earlier role), until it holds MIN_PER_ROLE. Refuses fewer employees than the matrix
    needs, since then the rule cannot hold.
    """
    ids = sorted(set(employee_ids))
    needed = MIN_PER_ROLE * len(ROLES)
    if len(ids) < needed:
        raise SynthError(f"the authority matrix needs at least {needed} employees")
    roles = {employee: weighted(seed, NAME, VERSION, employee, ROLE_WEIGHTS) for employee in ids}
    members: dict[str, list[str]] = {name: [] for name, _ in ROLES}
    for employee in ids:
        members[roles[employee]].append(employee)
    for name, _ in ROLES:
        while len(members[name]) < MIN_PER_ROLE:
            donor = max(members, key=lambda role: (len(members[role]), -_ORDER[role]))
            mover = min(members[donor], key=lambda e: (draw(seed, NAME, VERSION, e, 1), e))
            members[donor].remove(mover)
            members[name].append(mover)
            roles[mover] = name
    return roles


def choose_approver(
    seed: str,
    po_key: str,
    total: Decimal,
    creator: str | None,
    members: Mapping[str, Sequence[str]],
) -> str | None:
    """The approver of one purchase order, or None when no role covers the total.

    The lowest role whose limit covers the total and that has a candidate other than the creator;
    the candidate is picked by the purchase order key from the candidates sorted by id.
    """
    for name, limit in ROLES:
        if total > Decimal(limit):
            continue
        candidates = sorted(e for e in members.get(name, ()) if e != creator)
        if candidates:
            return pick(seed, NAME, VERSION, po_key, candidates)
    return None


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def generate(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
) -> GenResult:
    """Write the employee limits and purchase-order approvers of the BPI rows (one transaction)."""
    with conn.transaction(), conn.cursor() as cur:
        employees = list(stream(lambda: conn.cursor(name=f"{NAME}_emp"), EMPLOYEE_SQL, {}))
        eligible = [
            row
            for row in employees
            if is_eligible(str(row["user_code"]), is_system_actor=bool(row["is_system_actor"]))
        ]
        roles = assign_roles(seed, (str(row["id"]) for row in eligible))
        members: dict[str, list[str]] = {name: [] for name, _ in ROLES}
        for employee, role in sorted(roles.items()):
            members[role].append(employee)

        employee_rows: list[tuple[str, dict[str, object]]] = []
        for row in eligible:
            employee = str(row["id"])
            limit = role_limit(roles[employee])
            values: dict[str, object] = {
                "approval_limit_eur": limit,
                "_ont_hash": hash_row("Employee", {**row, "approval_limit_eur": limit}),
            }
            employee_rows.append((employee, values))
        employee_counts = apply_updates(
            cur,
            table="ont.employee",
            columns=("approval_limit_eur",),
            rows=employee_rows,
            load_id=load_id,
            loaded_at=loaded_at,
        )

        output = OutputHash()
        params: dict[str, object] = {
            "eligible": len(eligible),
            "excluded": len(employees) - len(eligible),
            "roles": {name: len(members[name]) for name, _ in ROLES},
        }
        for employee, values in employee_rows:
            output.add(employee, {"approval_limit_eur": str(values["approval_limit_eur"])})

        uncovered = 0
        po_count = 0

        def purchase_orders() -> Iterator[tuple[str, dict[str, object]]]:
            nonlocal uncovered, po_count
            for po in stream(lambda: conn.cursor(name=f"{NAME}_po"), PO_SQL, {}):
                po_count += 1
                po_id = str(po["id"])
                approver = choose_approver(
                    seed,
                    po_id,
                    Decimal(str(po["grand_total_eur"])),
                    _text(po["created_by_id"]),
                    members,
                )
                if approver is None:
                    uncovered += 1
                values: dict[str, object] = {
                    "approved_by_id": approver,
                    "_ont_hash": hash_row("PurchaseOrder", {**po, "approved_by_id": approver}),
                }
                output.add(po_id, {"approved_by_id": approver})
                yield po_id, values

        po_counts = apply_updates(
            cur,
            table="ont.purchase_order",
            columns=("approved_by_id",),
            rows=purchase_orders(),
            load_id=load_id,
            loaded_at=loaded_at,
        )
        params["no_role_covers"] = uncovered
        output.add("_params", params)

    counts: dict[str, TableCounts] = {
        "ont.employee": employee_counts,
        "ont.purchase_order": po_counts,
    }
    return GenResult(
        name=NAME,
        version=VERSION,
        counts=counts,
        rows_out=len(employee_rows) + po_count,
        output_sha256=output.hexdigest(),
        params=params,
    )
