"""ERPNext side of the action service's persons and service user (Phase 5, task 5.7a, A6).

Run inside the backend container:
    bench --site <site> execute ct_hooks.projection.actions_setup.run \
        --kwargs '{"authority_path": "/ct/work/authority.json"}'

The authority file (actions/config/authority.json) is not in the backend image, so the wiring task
copies it to a path the container can read and passes that path. CT_AUTHORITY_PATH is the fallback.

Every step is idempotent and reports created / updated / unchanged counts only; a second run on the
same site changes nothing. The steps:

1. The custom fields ct_on_behalf_of, ct_action_id and ct_scenario_ts (custom_fields.ensure).
2. One ERPNext System User per person of the authority file, named <user_code>@ct.localhost, enabled
   as the file says, holding the ERPNext roles of its service roles (SERVICE_TO_ERP_ROLES). A person
   with no service role gets no role. The persons never log in: no welcome email, no password.
3. The site config key ct_service_user, which guard.py reads to know the service user.
4. The service user holds the ERPNext roles the catalogue needs to run (CATALOGUE_SERVICE_ROLES).

plan() and the helpers are pure: no frappe import, so the host tests run with plain pytest. The
frappe adapter (read_users, apply, ensure_site_config, ensure_service_roles) imports frappe through
importlib inside each function, so this module loads without a bench.

Frappe derives user_type from the roles of a User (User.set_system_user): a user with no role that
has desk access is stored as "Website User". So user_type is never part of the desired state here.
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from ct_hooks.projection.rotate import SERVICE_USER

EMAIL_DOMAIN: Final[str] = "ct.localhost"
SITE_CONFIG_KEY: Final[str] = "ct_service_user"
AUTHORITY_ENV: Final[str] = "CT_AUTHORITY_PATH"

# Service role of authority.json -> ERPNext roles. A service role missing here is refused by plan().
SERVICE_TO_ERP_ROLES: Final[dict[str, tuple[str, ...]]] = {
    "AP_CLERK": ("Accounts User",),
    "AP_MANAGER": ("Accounts User", "Accounts Manager"),
    "BUYER": ("Purchase User",),
    "APPROVER": ("Purchase User", "Purchase Manager"),
}

# The roles the service user needs for the catalogue writes to run at all, read from the installed
# ERPNext v16 and frappe source (not from the spec). block_invoice and unblock_invoice check write
# on Purchase Invoice (Accounts User). Purchase Order create, submit, cancel, delete and
# update_status are all granted by Purchase Manager. email.make needs a System User and email on the
# Purchase Order (both met by Purchase Manager); its Communication is inserted with
# ignore_permissions. So Accounts Manager and Purchase User are not needed by the service user. The
# on-behalf-of person's roles are checked by guard.py, not by ERPNext's own permission check.
CATALOGUE_SERVICE_ROLES: Final[tuple[str, ...]] = ("Accounts User", "Purchase Manager")

Counts = dict[str, int]
CountsOutcome = Literal["created", "updated", "unchanged"]


class SetupError(RuntimeError):
    """The setup cannot run as the site or the authority file is. The message names the cause."""


@dataclass(frozen=True)
class UserState:
    """What ERPNext holds for one User: whether it is enabled and its explicit role rows."""

    enabled: bool
    roles: frozenset[str]


@dataclass(frozen=True)
class Op:
    """One change to one User. plan() emits only the changes; an unchanged user has no Op."""

    action: Literal["create", "update"]
    email: str
    full_name: str
    enabled: bool
    roles: frozenset[str]


def email_of(user_code: str) -> str:
    return f"{user_code}@{EMAIL_DOMAIN}"


def full_name_of(user_code: str) -> str:
    return " ".join(part.capitalize() for part in user_code.split(".") if part)


def erp_roles(service_roles: Iterable[str]) -> frozenset[str]:
    """The ERPNext roles of a person: the union of the roles of each service role."""
    roles: set[str] = set()
    for role in service_roles:
        if role not in SERVICE_TO_ERP_ROLES:
            raise SetupError(f"service role {role} has no ERPNext role in SERVICE_TO_ERP_ROLES")
        roles.update(SERVICE_TO_ERP_ROLES[role])
    return frozenset(roles)


def plan(authority: Mapping[str, Any], existing: Mapping[str, UserState]) -> list[Op]:
    """The creates and updates that bring the persons of `authority` to their desired state.

    `existing` maps an email to the stored state. A user that is missing gets a create; a user whose
    enabled flag or explicit role set differs gets an update. Roles not in the authority file are
    removed from a person's user, since the file is the source of the persons' roles.
    """
    ops: list[Op] = []
    seen: set[str] = set()
    for person in authority["users"]:
        code = str(person["user_code"])
        if code in seen:
            raise SetupError(f"user_code {code} appears twice in the authority file")
        seen.add(code)
        email = email_of(code)
        enabled = bool(person["enabled"])
        roles = erp_roles(str(role) for role in person["roles"])
        current = existing.get(email)
        if current is None:
            ops.append(Op("create", email, full_name_of(code), enabled, roles))
        elif current.enabled != enabled or current.roles != roles:
            ops.append(Op("update", email, full_name_of(code), enabled, roles))
    return ops


def counts_of(ops: list[Op], persons: int) -> Counts:
    """Counts for the persons step: the creates, the updates, and the persons that need neither."""
    created = sum(1 for op in ops if op.action == "create")
    updated = len(ops) - created
    return {"created": created, "updated": updated, "unchanged": persons - len(ops)}


def config_outcome(current: object, expected: str) -> CountsOutcome:
    """'created' when the site config key is absent, 'updated' when it differs, else 'unchanged'."""
    if current is None or current == "":
        return "created"
    return "unchanged" if current == expected else "updated"


def missing_roles(have: Iterable[str], need: Iterable[str]) -> list[str]:
    """The roles of `need` that `have` does not hold, in the order of `need`."""
    held = set(have)
    return [role for role in need if role not in held]


def load_authority(path: str | Path) -> dict[str, Any]:
    """The authority file as a dictionary. Raises SetupError when the file cannot be read."""
    try:
        loaded: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError(f"authority file {path} cannot be read: {type(exc).__name__}") from exc
    if not isinstance(loaded, dict) or not isinstance(loaded.get("users"), list):
        raise SetupError(f"authority file {path} has no users list")
    return loaded


# -- frappe adapter (imports frappe inside each function) ----------------------


def _frappe() -> Any:
    return importlib.import_module("frappe")


def read_users(emails: list[str]) -> dict[str, UserState]:
    """The stored state of the given users. A user that does not exist is absent from the result."""
    if not emails:
        return {}
    frappe = _frappe()
    rows = frappe.get_all("User", filters={"name": ["in", emails]}, fields=["name", "enabled"])
    role_rows = frappe.get_all(
        "Has Role",
        filters={"parenttype": "User", "parent": ["in", emails]},
        fields=["parent", "role"],
    )
    held: dict[str, set[str]] = {}
    for row in role_rows:
        held.setdefault(str(row["parent"]), set()).add(str(row["role"]))
    return {
        str(row["name"]): UserState(
            bool(row["enabled"]), frozenset(held.get(str(row["name"]), set()))
        )
        for row in rows
    }


def apply(op: Op) -> None:
    """Write one planned change. Creates never send a welcome email and never set a password."""
    frappe = _frappe()
    roles = [{"role": role} for role in sorted(op.roles)]
    if op.action == "create":
        frappe.get_doc(
            {
                "doctype": "User",
                "email": op.email,
                "first_name": op.full_name,
                "enabled": 1 if op.enabled else 0,
                "send_welcome_email": 0,
                "roles": roles,
            }
        ).insert(ignore_permissions=True)
        return
    doc = frappe.get_doc("User", op.email)
    doc.enabled = 1 if op.enabled else 0
    doc.set("roles", roles)
    doc.save(ignore_permissions=True)


def _users_step(authority: Mapping[str, Any]) -> Counts:
    persons = [email_of(str(person["user_code"])) for person in authority["users"]]
    ops = plan(authority, read_users(persons))
    for op in ops:
        apply(op)
    return counts_of(ops, len(persons))


def _custom_fields_step() -> Counts:
    module = importlib.import_module("ct_hooks.projection.custom_fields")
    return dict(module.ensure())


def ensure_site_config() -> CountsOutcome:
    """Write ct_service_user into the site config when it is not already the service user."""
    frappe = _frappe()
    outcome = config_outcome(frappe.conf.get(SITE_CONFIG_KEY), SERVICE_USER)
    if outcome != "unchanged":
        importlib.import_module("frappe.installer").update_site_config(
            SITE_CONFIG_KEY, SERVICE_USER
        )
        frappe.local.conf[SITE_CONFIG_KEY] = SERVICE_USER
    return outcome


def ensure_service_roles() -> CountsOutcome:
    """Add the catalogue roles the service user lacks. The service user must already exist."""
    frappe = _frappe()
    if not frappe.db.exists("User", SERVICE_USER):
        raise SetupError(f"service user {SERVICE_USER} is missing: run the bootstrap first")
    have = [
        str(row["role"])
        for row in frappe.get_all(
            "Has Role", filters={"parenttype": "User", "parent": SERVICE_USER}, fields=["role"]
        )
    ]
    missing = missing_roles(have, CATALOGUE_SERVICE_ROLES)
    if not missing:
        return "unchanged"
    doc = frappe.get_doc("User", SERVICE_USER)
    for role in missing:
        doc.append("roles", {"role": role})
    doc.save(ignore_permissions=True)
    return "updated"


def _one(outcome: CountsOutcome) -> Counts:
    counts: Counts = {"created": 0, "updated": 0, "unchanged": 0}
    counts[outcome] += 1
    return counts


def _authority_path(authority_path: str | None) -> str:
    path = authority_path or os.environ.get(AUTHORITY_ENV)
    if not path:
        raise SetupError(f"no authority file: pass authority_path or set {AUTHORITY_ENV}")
    return path


def run(authority_path: str | None = None) -> dict[str, Any]:
    """The bench entry point: set up the custom fields, the persons, the site config and the service
    user's roles. Returns counts per step and nothing else."""
    authority = load_authority(_authority_path(authority_path))
    frappe = _frappe()
    steps: dict[str, Counts] = {}
    steps["custom_fields"] = _custom_fields_step()
    frappe.db.commit()
    steps["users"] = _users_step(authority)
    frappe.db.commit()
    steps["site_config"] = _one(ensure_site_config())
    steps["service_roles"] = _one(ensure_service_roles())
    frappe.db.commit()
    return {"steps": steps}
