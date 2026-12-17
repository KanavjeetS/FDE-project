"""ERPNext v16 projection bootstrap (task 3.18, spec section 7.2).

Run inside the backend container:
    bench --site <site> execute ct_hooks.projection.bootstrap.run --kwargs '{}'

Every step is idempotent and reports created / updated / unchanged. A second run on the same site
changes nothing. Names that differ in v16.61.0 from the spec are handled here and noted in the
RUNBOOK; a settings field that does not exist raises BootstrapError("<Doctype>.<field> missing").
"""

from __future__ import annotations

import datetime
from decimal import Decimal
from typing import Any, Final

import frappe

from ct_hooks.projection import custom_fields

COMPANY: Final[str] = "companyID_0000"
ABBR: Final[str] = "C0"
CURRENCY: Final[str] = "EUR"
COUNTRY: Final[str] = "Netherlands"
DEFAULT_YEARS: Final[tuple[int, ...]] = (2017, 2018, 2019)
SUPPLIER_GROUP: Final[str] = "BPI Vendors"
ITEM_GROUP: Final[str] = "BPI Material Groups"
SERVICE_USER: Final[str] = "ct-service@ct.localhost"
SERVICE_ROLES: Final[tuple[str, ...]] = ("Purchase Manager", "Accounts User", "Stock User")
APPS_SETUP: Final[tuple[str, ...]] = ("frappe", "erpnext")

Counts = dict[str, int]


class BootstrapError(Exception):
    """A precondition or a setting of this ERPNext version is not as the spec expects."""


def _new() -> Counts:
    return {"created": 0, "updated": 0, "unchanged": 0}


def _merge(total: Counts, part: Counts) -> None:
    for key in total:
        total[key] += part.get(key, 0)


def _one(outcome: str) -> Counts:
    counts = _new()
    counts[outcome] += 1
    return counts


def _plain(value: Any) -> Any:
    if isinstance(value, datetime.datetime | datetime.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def read_value(doctype: str, fieldname: str, name: str | None = None) -> str:
    """Read-only helper for the live tests: repr of one stored value.

    A single doctype is read when name is None.
    """
    if name is None:
        value = frappe.db.get_single_value(doctype, fieldname)
    else:
        value = frappe.db.get_value(doctype, name, fieldname)
    return repr(_plain(value))


def setup_state() -> dict[str, int]:
    """Read-only: Installed Application.is_setup_complete for frappe and erpnext."""
    state: dict[str, int] = {}
    for app in APPS_SETUP:
        value = frappe.db.get_value("Installed Application", {"app_name": app}, "is_setup_complete")
        state[app] = int(value or 0)
    return state


def _fixtures() -> Counts:
    """Setup-wizard fixtures that a fresh v16 site lacks (probe finding, RUNBOOK 0.13)."""
    needed = (
        ("Supplier Group", "All Supplier Groups"),
        ("Warehouse Type", "Transit"),
    )
    if all(frappe.db.exists(doctype, name) for doctype, name in needed):
        return _one("unchanged")
    from erpnext.setup.setup_wizard.operations.install_fixtures import install

    install(country=COUNTRY)
    frappe.db.commit()
    for doctype, name in (
        *needed,
        ("Item Group", "All Item Groups"),
        ("UOM", "Nos"),
    ):
        if not frappe.db.exists(doctype, name):
            raise BootstrapError(f"{doctype} {name} missing after the fixture install")
    return _one("created")


def _company() -> Counts:
    if frappe.db.exists("Company", COMPANY):
        stored = frappe.db.get_value("Company", COMPANY, "default_currency")
        if stored != CURRENCY:
            raise BootstrapError(f"Company.default_currency is {stored}, expected {CURRENCY}")
        return _one("unchanged")
    frappe.get_doc(
        {
            "doctype": "Company",
            "company_name": COMPANY,
            "abbr": ABBR,
            "default_currency": CURRENCY,
            "country": COUNTRY,
            "create_chart_of_accounts_based_on": "Standard Template",
            "chart_of_accounts": "Standard",
        }
    ).insert(ignore_permissions=True)
    return _one("created")


def _company_default_warehouse() -> Counts:
    """v16 keeps default_warehouse on Company, not on Stock Settings (spec 7.2 step 5 amended)."""
    expected = f"Stores - {ABBR}"
    current = frappe.db.get_value("Company", COMPANY, "default_warehouse")
    if current == expected:
        return _one("unchanged")
    if not frappe.db.exists("Warehouse", expected):
        raise BootstrapError(f"Warehouse {expected} missing for Company.default_warehouse")
    frappe.db.set_value("Company", COMPANY, "default_warehouse", expected)
    return _one("updated")


def _fiscal_years(years: tuple[int, ...]) -> Counts:
    total = _new()
    for year in years:
        name = str(year)
        if frappe.db.exists("Fiscal Year", name):
            _merge(total, _one("unchanged"))
            continue
        frappe.get_doc(
            {
                "doctype": "Fiscal Year",
                "year": name,
                "year_start_date": f"{year}-01-01",
                "year_end_date": f"{year}-12-31",
                "companies": [{"company": COMPANY}],
            }
        ).insert(ignore_permissions=True)
        _merge(total, _one("created"))
    return total


def _ensure_values(doctype: str, values: dict[str, Any], name: str | None = None) -> Counts:
    """Compare each value with the stored one; set only the ones that differ."""
    doc = frappe.get_doc(doctype, name) if name else frappe.get_single(doctype)
    changed = False
    for fieldname, expected in values.items():
        if not doc.meta.has_field(fieldname):
            raise BootstrapError(f"{doctype}.{fieldname} missing")
        if _norm(doc.get(fieldname)) != _norm(expected):
            doc.set(fieldname, expected)
            changed = True
    if not changed:
        return _one("unchanged")
    doc.save(ignore_permissions=True)
    return _one("updated")


def _norm(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool | int):
        return str(int(value))
    return str(value)


SETTINGS: Final[tuple[tuple[str, dict[str, Any], str | None], ...]] = (
    (
        "Buying Settings",
        {
            "po_required": "No",
            "pr_required": "No",
            "maintain_same_rate": 0,
            "allow_multiple_items": 1,
            "supp_master_name": "Supplier Name",
        },
        None,
    ),
    (
        "Accounts Settings",
        {
            "check_supplier_invoice_uniqueness": 0,
            "role_allowed_to_over_bill": "System Manager",
        },
        None,
    ),
    (
        "Stock Settings",
        {"role_allowed_to_over_deliver_receive": "System Manager"},
        None,
    ),
    (
        "Global Defaults",
        {
            "default_company": COMPANY,
            "default_currency": CURRENCY,
            "disable_rounded_total": 1,
        },
        None,
    ),
    # `language` is mandatory and unset on a site where the setup wizard never ran.
    ("System Settings", {"language": "en", "time_zone": "UTC"}, None),
)


def _settings() -> Counts:
    total = _new()
    for doctype, values, name in SETTINGS:
        _merge(total, _ensure_values(doctype, values, name))
    return total


def _setup_complete() -> Counts:
    total = _new()
    for app in APPS_SETUP:
        docname = frappe.db.get_value("Installed Application", {"app_name": app}, "name")
        if not docname:
            raise BootstrapError(f"Installed Application for {app} missing")
        value = frappe.db.get_value("Installed Application", docname, "is_setup_complete")
        if int(value or 0) == 1:
            _merge(total, _one("unchanged"))
        else:
            frappe.db.set_value("Installed Application", docname, "is_setup_complete", 1)
            _merge(total, _one("updated"))
    return total


def _groups() -> Counts:
    total = _new()
    if frappe.db.exists("Supplier Group", SUPPLIER_GROUP):
        _merge(total, _one("unchanged"))
    else:
        frappe.get_doc(
            {
                "doctype": "Supplier Group",
                "supplier_group_name": SUPPLIER_GROUP,
                "parent_supplier_group": "All Supplier Groups",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        _merge(total, _one("created"))
    if frappe.db.exists("Item Group", ITEM_GROUP):
        _merge(total, _one("unchanged"))
    else:
        frappe.get_doc(
            {
                "doctype": "Item Group",
                "item_group_name": ITEM_GROUP,
                "parent_item_group": "All Item Groups",
                "is_group": 0,
            }
        ).insert(ignore_permissions=True)
        _merge(total, _one("created"))
    return total


def _service_user() -> Counts:
    if not frappe.db.exists("User", SERVICE_USER):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": SERVICE_USER,
                "first_name": "CT Service",
                "user_type": "System User",
                "enabled": 1,
                "send_welcome_email": 0,
                "roles": [{"role": role} for role in SERVICE_ROLES],
            }
        ).insert(ignore_permissions=True)
        return _one("created")
    user = frappe.get_doc("User", SERVICE_USER)
    have = {row.role for row in user.roles}
    missing = [role for role in SERVICE_ROLES if role not in have]
    if not missing and user.enabled == 1:
        return _one("unchanged")
    for role in missing:
        user.append("roles", {"role": role})
    user.enabled = 1
    user.save(ignore_permissions=True)
    return _one("updated")


def _custom_fields() -> Counts:
    return dict(custom_fields.ensure())  # type: ignore[return-value]


def run(
    company: str = COMPANY,
    abbr: str = ABBR,
    years: list[int] | tuple[int, ...] = DEFAULT_YEARS,
) -> dict[str, Any]:
    """Bootstrap the site; return totals plus the outcome of every step (counts only)."""
    if (company, abbr) != (COMPANY, ABBR):
        raise BootstrapError("only companyID_0000 / C0 is supported by this bootstrap")
    steps: list[tuple[str, Any]] = [
        ("fixtures", _fixtures),
        ("company", _company),
        ("fiscal_years", lambda: _fiscal_years(tuple(int(y) for y in years))),
        ("company_default_warehouse", _company_default_warehouse),
        ("settings", _settings),
        ("setup_complete", _setup_complete),
        ("groups", _groups),
        ("custom_fields", _custom_fields),
        ("service_user", _service_user),
    ]
    total = _new()
    per_step: dict[str, Counts] = {}
    for name, step in steps:
        counts = step()
        per_step[name] = counts
        _merge(total, counts)
        frappe.db.commit()
    return {**total, "steps": per_step}


def selftest() -> dict[str, bool]:
    """Check the unique keys on a Purchase Order. Everything it writes is rolled back."""
    result = {"duplicate_refused": False, "empty_keys_ok": False}
    supplier = "CT-SELFTEST-SUPPLIER"
    item = "CT-SELFTEST-ITEM"
    try:
        frappe.get_doc(
            {
                "doctype": "Supplier",
                "supplier_name": supplier,
                "supplier_group": SUPPLIER_GROUP,
                "ct_source_key": "ct-selftest-supplier",
            }
        ).insert(ignore_permissions=True)
        frappe.get_doc(
            {
                "doctype": "Item",
                "item_code": item,
                "item_name": "CT selftest",
                "item_group": ITEM_GROUP,
                "stock_uom": "Nos",
                "is_purchase_item": 1,
                "ct_source_key": "ct-selftest-item",
            }
        ).insert(ignore_permissions=True)

        def purchase_order(source_key: str | None) -> Any:
            return frappe.get_doc(
                {
                    "doctype": "Purchase Order",
                    "company": COMPANY,
                    "supplier": supplier,
                    "transaction_date": "2019-03-01",
                    "schedule_date": "2019-03-10",
                    "currency": CURRENCY,
                    "ct_source_key": source_key,
                    "items": [
                        {
                            "item_code": item,
                            "qty": 1,
                            "rate": 10,
                            "schedule_date": "2019-03-10",
                        }
                    ],
                }
            )

        purchase_order("ct-selftest-po").insert(ignore_permissions=True)
        frappe.db.savepoint("ct_selftest_dup")
        try:
            purchase_order("ct-selftest-po").insert(ignore_permissions=True)
        except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
            result["duplicate_refused"] = True
            frappe.db.rollback(save_point="ct_selftest_dup")
        purchase_order(None).insert(ignore_permissions=True)
        purchase_order(None).insert(ignore_permissions=True)
        result["empty_keys_ok"] = True
    finally:
        frappe.db.rollback()
    return result
