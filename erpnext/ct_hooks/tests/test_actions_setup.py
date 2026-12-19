"""Host tests for the ERPNext persons and service user setup (task 5.7a, PHASE_5_PLAN A6).

plan(), the role mapping and the counts are pure: they run with plain pytest. The frappe adapter
(read_users, apply, ensure_site_config, ensure_service_roles) is not exercised here; the live check
is the bench run on learner1.localhost in task 5.7 wiring and Gate 5.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path
from typing import Any, Final

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

from ct_hooks import guard  # noqa: E402
from ct_hooks.projection import actions_setup, rotate  # noqa: E402
from ct_hooks.projection.actions_setup import (  # noqa: E402
    AUTHORITY_ENV,
    CATALOGUE_SERVICE_ROLES,
    SERVICE_TO_ERP_ROLES,
    SITE_CONFIG_KEY,
    Op,
    SetupError,
    UserState,
    config_outcome,
    counts_of,
    email_of,
    erp_roles,
    full_name_of,
    load_authority,
    missing_roles,
    plan,
    run,
)

REPO_ROOT = CT_HOOKS_ROOT.parents[1]
AUTHORITY_PATH = REPO_ROOT / "actions" / "config" / "authority.json"
BOOTSTRAP = CT_HOOKS_ROOT / "ct_hooks" / "projection" / "bootstrap.py"
SERVICE = "ct-service@ct.localhost"

ACCOUNTS_USER: Final[str] = "Accounts User"
ACCOUNTS_MANAGER: Final[str] = "Accounts Manager"
PURCHASE_USER: Final[str] = "Purchase User"
PURCHASE_MANAGER: Final[str] = "Purchase Manager"

EXPECTED_ROLES: Final[dict[str, frozenset[str]]] = {
    "ana.clerk": frozenset({ACCOUNTS_USER}),
    "mia.manager": frozenset({ACCOUNTS_USER, ACCOUNTS_MANAGER}),
    "mo.manager2": frozenset({ACCOUNTS_USER, ACCOUNTS_MANAGER}),
    "ben.buyer": frozenset({PURCHASE_USER}),
    "alex.approver": frozenset({PURCHASE_USER, PURCHASE_MANAGER}),
    "sam.approver": frozenset({PURCHASE_USER, PURCHASE_MANAGER}),
    "nora.norole": frozenset(),
}


def _authority() -> dict[str, Any]:
    return load_authority(AUTHORITY_PATH)


def _stored(ops: list[Op]) -> dict[str, UserState]:
    """The state ERPNext would hold after the given creates or updates were applied."""
    return {op.email: UserState(op.enabled, op.roles) for op in ops}


def _first_run() -> dict[str, UserState]:
    return _stored(plan(_authority(), {}))


def _op_for(ops: list[Op], code: str) -> Op:
    matches = [op for op in ops if op.email == email_of(code)]
    assert len(matches) == 1, f"expected one op for {code}, got {len(matches)}"
    return matches[0]


# -- the authority file and the persons ----------------------------------------


def test_authority_file_has_the_seven_persons() -> None:
    codes = [person["user_code"] for person in _authority()["users"]]
    assert sorted(codes) == sorted(EXPECTED_ROLES)


def test_plan_on_empty_site_creates_all_seven_with_ct_localhost_emails() -> None:
    ops = plan(_authority(), {})
    assert len(ops) == 7
    assert all(op.action == "create" for op in ops)
    assert sorted(op.email for op in ops) == sorted(
        f"{code}@ct.localhost" for code in EXPECTED_ROLES
    )
    assert all(op.enabled for op in ops)


@pytest.mark.parametrize(("code", "roles"), sorted(EXPECTED_ROLES.items()))
def test_each_person_gets_the_erp_roles_of_its_service_roles(
    code: str, roles: frozenset[str]
) -> None:
    op = _op_for(plan(_authority(), {}), code)
    assert op.roles == roles


def test_nora_gets_no_roles_and_is_enabled() -> None:
    op = _op_for(plan(_authority(), {}), "nora.norole")
    assert op.action == "create"
    assert op.roles == frozenset()
    assert op.enabled is True


def test_no_person_holds_accounts_or_purchase_roles_it_was_not_given() -> None:
    authority = _authority()
    for person in authority["users"]:
        code = person["user_code"]
        allowed = {role for service in person["roles"] for role in SERVICE_TO_ERP_ROLES[service]}
        assert _op_for(plan(authority, {}), code).roles == allowed


# -- idempotency and changes --------------------------------------------------


def test_second_run_on_the_same_site_plans_nothing() -> None:
    assert plan(_authority(), _first_run()) == []


def test_changed_role_set_is_an_update_with_the_full_desired_set() -> None:
    stored = _first_run()
    stored[email_of("mia.manager")] = UserState(True, frozenset({ACCOUNTS_USER}))
    ops = plan(_authority(), stored)
    assert len(ops) == 1
    assert ops[0].action == "update"
    assert ops[0].email == "mia.manager@ct.localhost"
    assert ops[0].roles == EXPECTED_ROLES["mia.manager"]


def test_disabled_user_is_enabled_again() -> None:
    stored = _first_run()
    stored[email_of("ben.buyer")] = UserState(False, EXPECTED_ROLES["ben.buyer"])
    ops = plan(_authority(), stored)
    assert [(op.action, op.email, op.enabled) for op in ops] == [
        ("update", "ben.buyer@ct.localhost", True)
    ]


def test_extra_role_on_a_person_is_removed() -> None:
    stored = _first_run()
    stored[email_of("ben.buyer")] = UserState(True, frozenset({PURCHASE_USER, "Stock User"}))
    op = _op_for(plan(_authority(), stored), "ben.buyer")
    assert op.action == "update"
    assert op.roles == frozenset({PURCHASE_USER})


def test_nora_holding_a_role_is_updated_to_none() -> None:
    stored = _first_run()
    stored[email_of("nora.norole")] = UserState(True, frozenset({ACCOUNTS_USER}))
    op = _op_for(plan(_authority(), stored), "nora.norole")
    assert op.action == "update"
    assert op.roles == frozenset()


def test_missing_users_are_created_and_present_ones_left_alone() -> None:
    stored = {email_of("ana.clerk"): UserState(True, frozenset({ACCOUNTS_USER}))}
    ops = plan(_authority(), stored)
    assert len(ops) == 6
    assert all(op.action == "create" for op in ops)
    assert email_of("ana.clerk") not in {op.email for op in ops}


def test_users_outside_the_authority_file_are_not_touched() -> None:
    stored = _first_run()
    stored["someone.else@ct.localhost"] = UserState(True, frozenset({"System Manager"}))
    assert plan(_authority(), stored) == []


def test_duplicate_user_code_is_refused() -> None:
    authority = _authority()
    authority["users"].append(dict(authority["users"][0]))
    with pytest.raises(SetupError, match="appears twice"):
        plan(authority, {})


# -- the role mapping ----------------------------------------------------------


@pytest.mark.parametrize(
    ("service_roles", "expected"),
    [
        (["AP_CLERK"], frozenset({ACCOUNTS_USER})),
        (["AP_MANAGER"], frozenset({ACCOUNTS_USER, ACCOUNTS_MANAGER})),
        (["BUYER"], frozenset({PURCHASE_USER})),
        (["APPROVER"], frozenset({PURCHASE_USER, PURCHASE_MANAGER})),
        ([], frozenset()),
    ],
)
def test_erp_roles_maps_each_service_role(
    service_roles: list[str], expected: frozenset[str]
) -> None:
    assert erp_roles(service_roles) == expected


def test_erp_roles_refuses_an_unknown_service_role() -> None:
    with pytest.raises(SetupError, match="NO_SUCH_ROLE"):
        erp_roles(["NO_SUCH_ROLE"])


def test_plan_refuses_an_unknown_service_role() -> None:
    authority = _authority()
    authority["users"][0]["roles"] = ["AP_JANITOR"]
    with pytest.raises(SetupError, match="AP_JANITOR"):
        plan(authority, {})


def test_full_name_is_the_user_code_in_title_case() -> None:
    assert full_name_of("ana.clerk") == "Ana Clerk"
    assert full_name_of("mo.manager2") == "Mo Manager2"


# -- counts ---------------------------------------------------------------------


def test_counts_on_first_run_are_all_created() -> None:
    counts = counts_of(plan(_authority(), {}), 7)
    assert counts == {"created": 7, "updated": 0, "unchanged": 0}


def test_counts_on_second_run_are_all_unchanged() -> None:
    counts = counts_of(plan(_authority(), _first_run()), 7)
    assert counts == {"created": 0, "updated": 0, "unchanged": 7}


def test_counts_mix_creates_updates_and_unchanged() -> None:
    stored = _first_run()
    del stored[email_of("ana.clerk")]
    stored[email_of("ben.buyer")] = UserState(False, EXPECTED_ROLES["ben.buyer"])
    counts = counts_of(plan(_authority(), stored), 7)
    assert counts == {"created": 1, "updated": 1, "unchanged": 5}


# -- site config and service roles (pure parts) ----------------------------------


def test_config_outcome_absent_is_created() -> None:
    assert config_outcome(None, SERVICE) == "created"
    assert config_outcome("", SERVICE) == "created"


def test_config_outcome_other_value_is_updated() -> None:
    assert config_outcome("someone@ct.localhost", SERVICE) == "updated"


def test_config_outcome_same_value_is_unchanged() -> None:
    assert config_outcome(SERVICE, SERVICE) == "unchanged"


def test_missing_roles_keeps_the_order_of_the_need() -> None:
    assert missing_roles(["Accounts User"], ("Purchase Manager", "Accounts User")) == [
        "Purchase Manager"
    ]
    assert missing_roles([], ("Accounts User", "Purchase Manager")) == [
        "Accounts User",
        "Purchase Manager",
    ]
    assert missing_roles(["Accounts User", "Purchase Manager"], CATALOGUE_SERVICE_ROLES) == []


def test_catalogue_roles_are_held_by_the_bootstrap_service_user() -> None:
    bootstrap_roles = _bootstrap_constant("SERVICE_ROLES")
    assert isinstance(bootstrap_roles, tuple)
    assert set(CATALOGUE_SERVICE_ROLES) <= set(bootstrap_roles)


def test_service_user_matches_rotate_and_guard() -> None:
    assert (
        actions_setup.SERVICE_USER == rotate.SERVICE_USER == guard.DEFAULT_SERVICE_USER == SERVICE
    )
    assert SITE_CONFIG_KEY == guard.SERVICE_USER_KEY


def test_service_user_matches_bootstrap() -> None:
    assert _bootstrap_constant("SERVICE_USER") == actions_setup.SERVICE_USER


def _bootstrap_constant(name: str) -> object:
    tree = ast.parse(BOOTSTRAP.read_text(encoding="utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and isinstance(node.value, ast.Constant | ast.Tuple)
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} is not a constant in bootstrap.py")


# -- reading the authority file and refusing bad input -------------------------


def test_load_authority_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SetupError, match="cannot be read"):
        load_authority(tmp_path / "absent.json")


def test_load_authority_refuses_a_file_without_users(tmp_path: Path) -> None:
    path = tmp_path / "authority.json"
    path.write_text(json.dumps({"roles": []}), encoding="utf-8")
    with pytest.raises(SetupError, match="no users list"):
        load_authority(path)


def test_run_refuses_to_start_without_an_authority_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(AUTHORITY_ENV, raising=False)
    with pytest.raises(SetupError, match="no authority file"):
        run()
