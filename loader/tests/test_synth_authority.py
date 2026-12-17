"""Authority generator B5 (Phase 3, task 3.9; spec §2.4 row B5, §2.7).

Pure cores only: role assignment, eligibility and approver choice. The SQL writes are exercised by
tests/smoke/test_synth_live.py (task C1).
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

import pytest

from ct_loader.synth import authority
from ct_loader.synth.common import SynthError, draw

SEED = "20261213"
EMPLOYEES = [f"emp.bpi.User{i:03d}" for i in range(60)]


def _members(roles: dict[str, str]) -> dict[str, list[str]]:
    members: dict[str, list[str]] = {name: [] for name, _ in authority.ROLES}
    for employee, role in sorted(roles.items()):
        members[role].append(employee)
    return members


def test_roles_and_limits_match_the_spec() -> None:
    assert authority.ROLES == (
        ("BUYER", 10_000),
        ("TEAM_LEAD", 50_000),
        ("MANAGER", 250_000),
        ("DIRECTOR", 1_000_000),
        ("EXECUTIVE", 10_000_000),
    )
    assert authority.role_limit("MANAGER") == Decimal("250000")


def test_every_role_has_at_least_three_members_and_every_employee_one_role() -> None:
    roles = authority.assign_roles(SEED, EMPLOYEES)
    counts = Counter(roles.values())
    assert set(counts) == {name for name, _ in authority.ROLES}
    assert all(counts[name] >= 3 for name, _ in authority.ROLES)
    assert sum(counts.values()) == len(EMPLOYEES)
    assert set(roles) == set(EMPLOYEES)


def test_too_few_employees_for_the_matrix_is_refused() -> None:
    with pytest.raises(SynthError, match="at least 15"):
        authority.assign_roles(SEED, EMPLOYEES[:14])


def test_assignment_does_not_depend_on_input_order() -> None:
    forward = authority.assign_roles(SEED, EMPLOYEES)
    assert forward == authority.assign_roles(SEED, list(reversed(EMPLOYEES)))


def test_the_seed_changes_the_assignment() -> None:
    assert authority.assign_roles(SEED, EMPLOYEES) != authority.assign_roles("7", EMPLOYEES)


def test_batch_and_system_users_are_not_eligible() -> None:
    assert authority.is_eligible("User001", is_system_actor=False)
    assert not authority.is_eligible("batch_load", is_system_actor=False)
    assert not authority.is_eligible("User001", is_system_actor=True)


def test_approver_limit_covers_the_total_is_not_the_creator_and_is_the_lowest_such_role() -> None:
    roles = authority.assign_roles(SEED, EMPLOYEES)
    members = _members(roles)
    role_index = {name: i for i, (name, _) in enumerate(authority.ROLES)}
    for i in range(500):
        total = Decimal(f"{1 + 9_000_000 * draw(SEED, 'total', '1', str(i)):.2f}")
        creator = EMPLOYEES[i % len(EMPLOYEES)]
        approver = authority.choose_approver(SEED, f"po.bpi.{i}", total, creator, members)
        assert approver is not None
        assert approver != creator
        role = roles[approver]
        assert total <= authority.role_limit(role)
        index = role_index[role]
        if index > 0:
            assert total > authority.role_limit(authority.ROLES[index - 1][0])


def test_approver_choice_is_deterministic() -> None:
    members = _members(authority.assign_roles(SEED, EMPLOYEES))
    first = authority.choose_approver(SEED, "po.bpi.1", Decimal("900.00"), None, members)
    assert first == authority.choose_approver(SEED, "po.bpi.1", Decimal("900.00"), None, members)


def test_the_creator_is_skipped_and_the_next_role_up_takes_over() -> None:
    members = {
        "BUYER": ["emp.bpi.A"],
        "TEAM_LEAD": ["emp.bpi.B", "emp.bpi.C"],
        "MANAGER": ["emp.bpi.D"],
        "DIRECTOR": ["emp.bpi.E"],
        "EXECUTIVE": ["emp.bpi.F"],
    }
    approver = authority.choose_approver(SEED, "po.bpi.9", Decimal("5.00"), "emp.bpi.A", members)
    assert approver in {"emp.bpi.B", "emp.bpi.C"}


def test_a_total_above_every_limit_has_no_approver() -> None:
    members = _members(authority.assign_roles(SEED, EMPLOYEES))
    total = Decimal("10000000.01")
    assert authority.choose_approver(SEED, "po.bpi.2", total, None, members) is None
