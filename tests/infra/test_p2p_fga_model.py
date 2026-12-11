"""Offline checks of the P2P OpenFGA model (Phase 2, task 2.13; spec_2_13 section 1.2).

No OpenFGA server is needed. The model is parsed with the DSL subset that the api-gateway
converter understands (server.ts:1594-1690), and a small evaluator answers "may this user hold
this relation on this object" over the tuples that foundry_auth.py and the bridge write. The
live checks are in tests/smoke/test_openfoundry_fga_live.py.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
MODEL_PATH: Final[Path] = REPO_ROOT / "packs" / "p2p" / "permissions" / "p2p-roles.fga"
SCHEMA_DIR: Final[Path] = REPO_ROOT / "packs" / "p2p" / "schema"
ACTIONS_PATH: Final[Path] = SCHEMA_DIR / "actions.odl"
USERS_PATH: Final[Path] = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"

ORG: Final[str] = "organization:org.ct.fixture"
ORG_ROLES: Final[tuple[str, ...]] = (
    "buyer",
    "ap_clerk",
    "ap_manager",
    "approver",
    "analyst",
    "admin",
)
DEFINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^define [a-z_]+: (\[(user|organization)\]|[a-z_]+( from org)?)( or ([a-z_]+( from org)?))*$"
)
TYPE_RE: Final[re.Pattern[str]] = re.compile(r"^type ([a-z_]+)$")
ODL_OBJECT_RE: Final[re.Pattern[str]] = re.compile(r"^type (\w+) @objectType\b", re.MULTILINE)
ODL_ACTION_RE: Final[re.Pattern[str]] = re.compile(
    r'^type (\w+) @actionType\(permission: "([a-z_]+)"\) \{(.*?)^\}',
    re.MULTILINE | re.DOTALL,
)
ODL_PARAM_RE: Final[re.Pattern[str]] = re.compile(r"^\s+\w+: (\w+)!? @param", re.MULTILINE)
SNAKE_RE: Final[re.Pattern[str]] = re.compile(r"(?<!^)(?=[A-Z])")

# The object each relation is checked on (spec section 1.2 table; invoice for viewer).
OBJECT_FOR: Final[dict[str, str]] = {
    "viewer": "invoice:inv.fixture.000001",
    "can_hold": "invoice:inv.fixture.000001",
    "can_release": "invoice:inv.fixture.000001",
    "can_raise_po": "supplier:sup.fixture.000001",
    "can_approve": "purchase_order:po.fixture.000001",
    "can_query": "supplier:sup.fixture.000001",
}
RELATIONS: Final[tuple[str, ...]] = tuple(OBJECT_FOR)
INVOICE_RELATIONS: Final[tuple[str, ...]] = ("viewer", "can_hold", "can_release")
ORPHAN: Final[str] = "invoice:fgatest-orphan"

EXPECTED: Final[dict[str, dict[str, bool]]] = {
    "ct-buyer": {
        "viewer": True,
        "can_hold": False,
        "can_release": False,
        "can_raise_po": True,
        "can_approve": False,
        "can_query": True,
    },
    "ct-ap-clerk": {
        "viewer": True,
        "can_hold": True,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": True,
    },
    "ct-ap-manager": {
        "viewer": True,
        "can_hold": True,
        "can_release": True,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": False,
    },
    "ct-ap-manager-2": {
        "viewer": True,
        "can_hold": True,
        "can_release": True,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": False,
    },
    "ct-approver": {
        "viewer": True,
        "can_hold": False,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": True,
        "can_query": False,
    },
    "ct-analyst": {
        "viewer": True,
        "can_hold": False,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": False,
    },
    "ct-admin": {
        "viewer": True,
        "can_hold": False,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": False,
    },
    "ct-nobody": {
        "viewer": False,
        "can_hold": False,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": False,
    },
    "ct-fga-only": {
        "viewer": True,
        "can_hold": True,
        "can_release": False,
        "can_raise_po": False,
        "can_approve": False,
        "can_query": True,
    },
}


def snake(name: str) -> str:
    """openfga.ts toSnakeCase: PoItem -> po_item, PurchaseOrder -> purchase_order."""
    return SNAKE_RE.sub("_", name).lower()


def object_type_names() -> list[str]:
    """The PascalCase names of every @objectType in packs/p2p/schema (16 in the pack)."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in sorted(SCHEMA_DIR.glob("*.odl")))
    return ODL_OBJECT_RE.findall(text)


@dataclass(frozen=True)
class Model:
    """type -> relation -> the 'or' terms of its define line, e.g. ['viewer from org']."""

    types: dict[str, dict[str, list[str]]]


def parse_model(text: str) -> Model:
    types: dict[str, dict[str, list[str]]] = {}
    current: str | None = None
    for line in text.splitlines():
        if not line.strip() or line in ("model", "  schema 1.1", "  relations"):
            continue
        type_match = TYPE_RE.fullmatch(line)
        if type_match:
            current = type_match.group(1)
            types[current] = {}
            continue
        assert line.startswith("    define "), f"unexpected line: {line!r}"
        assert current is not None, f"define outside a type: {line!r}"
        define = line.strip()
        assert DEFINE_RE.fullmatch(define), f"define line outside the V9 subset: {line!r}"
        name, _, body = define[len("define ") :].partition(": ")
        assert name not in types[current], f"{current}.{name} is defined twice"
        types[current][name] = body.split(" or ")
    return Model(types=types)


def allowed(
    model: Model,
    tuples: frozenset[tuple[str, str, str]],
    user: str,
    relation: str,
    obj: str,
    depth: int = 0,
) -> bool:
    """Evaluate one check. Tuples are (subject, relation, object); the subject is a user or org."""
    assert depth < 10, "model recursion too deep"
    terms = model.types[obj.split(":", 1)[0]][relation]
    for term in terms:
        if term.startswith("["):
            if (user, relation, obj) in tuples:
                return True
        elif " from " in term:
            computed, _, tupleset = term.partition(" from ")
            for subject, rel, parent in tuples:
                if (
                    parent == obj
                    and rel == tupleset
                    and allowed(model, tuples, user, computed, subject, depth + 1)
                ):
                    return True
        elif allowed(model, tuples, user, term, obj, depth + 1):
            return True
    return False


def load_users() -> list[dict[str, str | list[str]]]:
    data = json.loads(USERS_PATH.read_text(encoding="utf-8"))
    users: list[dict[str, str | list[str]]] = data["users"]
    return users


def org_tuples(users: list[dict[str, str | list[str]]]) -> frozenset[tuple[str, str, str]]:
    """Tuples as foundry_auth.py writes them, plus the bridge's org tuple for each gate object."""
    tuples: set[tuple[str, str, str]] = set()
    for user in users:
        roles = user["fgaRoles"]
        assert isinstance(roles, list)
        for role in roles:
            tuples.add((f"user:{user['id']}", role, ORG))
    for obj in OBJECT_FOR.values():
        tuples.add((ORG, "org", obj))
    return frozenset(tuples)


@pytest.fixture(scope="module")
def model() -> Model:
    return parse_model(MODEL_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def users() -> list[dict[str, str | list[str]]]:
    return load_users()


def test_header_is_the_fga_dsl_version_1_1() -> None:
    lines = [line for line in MODEL_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines[:2] == ["model", "  schema 1.1"]


def test_types_are_user_organization_and_the_sixteen_pack_objects(model: Model) -> None:
    objects = object_type_names()
    assert len(objects) == 16, objects
    assert set(model.types) == {"user", "organization", *(snake(n) for n in objects)}


def test_every_object_type_has_viewer_and_org_except_organization(model: Model) -> None:
    for name in object_type_names():
        type_name = snake(name)
        relations = model.types[type_name]
        assert "viewer" in relations, f"{type_name} has no viewer (production boot would fail)"
        if type_name == "organization":
            assert "org" not in relations, "an organization has no org tuple (spec 1.1)"
        else:
            assert relations.get("org") == ["[organization]"], type_name
            assert relations["viewer"] == ["viewer from org"], type_name


def test_organization_holds_the_business_roles_and_admin_as_direct_users(model: Model) -> None:
    org = model.types["organization"]
    for role in ORG_ROLES:
        assert org[role] == ["[user]"], role
    assert org["viewer"] == list(ORG_ROLES)


def test_no_editor_and_no_user_viewer_on_any_object(model: Model) -> None:
    for type_name, relations in model.types.items():
        assert "editor" not in relations, type_name
        if type_name != "organization":
            assert "[user]" not in relations.get("viewer", []), type_name


def test_user_subjects_appear_only_under_organization(model: Model) -> None:
    assert model.types["user"] == {}
    for type_name, relations in model.types.items():
        if type_name == "organization":
            continue
        for relation, terms in relations.items():
            assert "[user]" not in terms, f"{type_name}.{relation}"


def test_admin_is_in_no_business_relation(model: Model) -> None:
    for type_name, relations in model.types.items():
        for relation, terms in relations.items():
            if relation.startswith("can_"):
                assert not any(term.split(" ")[0] == "admin" for term in terms), (
                    f"{type_name}.{relation}"
                )


def test_business_relations_are_the_plan_roles(model: Model) -> None:
    assert model.types["invoice"]["can_hold"] == ["ap_clerk from org", "ap_manager from org"]
    assert model.types["invoice"]["can_release"] == ["ap_manager from org"]
    assert model.types["supplier"]["can_raise_po"] == ["buyer from org"]
    assert model.types["supplier"]["can_query"] == ["buyer from org", "ap_clerk from org"]
    assert model.types["purchase_order"]["can_approve"] == ["approver from org"]


def test_every_action_permission_is_a_relation_on_its_target_type(model: Model) -> None:
    objects = set(object_type_names())
    found = ODL_ACTION_RE.findall(ACTIONS_PATH.read_text(encoding="utf-8"))
    assert found, "actions.odl declares no @actionType"
    for action, permission, body in found:
        target = next((name for name in ODL_PARAM_RE.findall(body) if name in objects), None)
        assert target is not None, f"{action} has no object-typed @param"
        assert permission in model.types[snake(target)], f"{action}: {target}.{permission}"


def test_the_users_file_has_exactly_the_expected_users(
    users: list[dict[str, str | list[str]]],
) -> None:
    assert {str(user["username"]) for user in users} == set(EXPECTED)


@pytest.mark.parametrize("relation", RELATIONS)
def test_openfoundry_fga_expected_relations(
    model: Model, users: list[dict[str, str | list[str]]], relation: str
) -> None:
    tuples = org_tuples(users)
    for user in users:
        name = str(user["username"])
        got = allowed(model, tuples, f"user:{user['id']}", relation, OBJECT_FOR[relation])
        assert got == EXPECTED[name][relation], f"{name} {relation}"


@pytest.mark.parametrize("relation", INVOICE_RELATIONS)
def test_an_invoice_without_an_org_tuple_is_denied_to_everyone(
    model: Model, users: list[dict[str, str | list[str]]], relation: str
) -> None:
    tuples = org_tuples(users)
    for user in users:
        assert not allowed(model, tuples, f"user:{user['id']}", relation, ORPHAN), user["username"]


@pytest.mark.parametrize("name", object_type_names())
def test_an_analyst_may_view_every_pack_object(
    model: Model, users: list[dict[str, str | list[str]]], name: str
) -> None:
    analyst = f"user:{next(u['id'] for u in users if u['username'] == 'ct-analyst')}"
    obj = ORG if name == "Organization" else f"{snake(name)}:fgatest-1"
    tuples = frozenset({(analyst, "analyst", ORG), (ORG, "org", obj)})
    assert allowed(model, tuples, analyst, "viewer", obj)
