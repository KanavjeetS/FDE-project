# ruff: noqa: S603 - runs the repo's own scripts and docker compose with fixed argv
"""Live ERPNext bootstrap tests (task 3.18, spec section 7.5).

Needs the erp profile up (`make up-erp`). The session fixture creates the scratch site
`ct-scratch-<pid>.localhost` with infra/scripts/new_site.sh, runs the bootstrap and the masters
once, and drops the site at the end. Bench calls run inside the backend container through
compose, with no secret on a command line. Skipped when ERPNext does not answer on ERPNEXT_URL.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
COMPOSE = [
    "docker",
    "compose",
    "--env-file",
    str(REPO / ".env"),
    "-f",
    str(REPO / "infra" / "docker-compose.yml"),
    "--profile",
    "core",
    "--profile",
    "erp",
]
FIXTURE = REPO / "erpnext" / "ct_hooks" / "tests" / "fixtures" / "input_min.jsonl"
ERP_URL = os.environ.get("ERPNEXT_URL", "http://localhost:8080")
COMPANY = "companyID_0000"


def _erp_answers() -> bool:
    try:
        request = urllib.request.Request(  # noqa: S310 - the local ERPNEXT_URL only
            f"{ERP_URL}/api/method/ping", headers={"Host": "erp.localhost"}
        )
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310 - local URL
            return b"pong" in response.read()
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _erp_answers(), reason="erp profile is down (make up-erp)")


def _bench(site: str, *args: str) -> str:
    """Run `bench --site SITE execute ...` in the backend container and return its stdout."""
    result = subprocess.run(
        [*COMPOSE, "exec", "-T", "backend", "bench", "--site", site, "execute", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def _last_value(stdout: str) -> Any:
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert lines, "bench printed nothing"
    # bench prints dicts as JSON (true/false/null) and strings without their outer quotes, so
    # read_value's repr() arrives as a Python literal.
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError:
        return ast.literal_eval(lines[-1])


def _call(site: str, dotted: str, **kwargs: Any) -> Any:
    # bench evaluates --kwargs as Python, not JSON: an unset argument is left out, not sent as null.
    given = {key: value for key, value in kwargs.items() if value is not None}
    return _last_value(_bench(site, dotted, "--kwargs", json.dumps(given)))


def _read(site: str, doctype: str, fieldname: str, name: str | None = None) -> Any:
    """Read one value through the bootstrap module's read-only helper (None when absent)."""
    return _call(
        site,
        "ct_hooks.projection.bootstrap.read_value",
        doctype=doctype,
        fieldname=fieldname,
        name=name,
    )


@pytest.fixture(scope="session")
def scratch_site() -> Iterator[str]:
    site = f"ct-scratch-{os.getpid()}.localhost"
    subprocess.run(
        [str(REPO / "infra" / "scripts" / "new_site.sh"), site],
        cwd=REPO,
        check=True,
        timeout=1500,
    )
    try:
        yield site
    finally:
        subprocess.run(
            [str(REPO / "infra" / "scripts" / "drop_site.sh"), site],
            cwd=REPO,
            check=False,
            timeout=600,
        )


@pytest.fixture(scope="session")
def bootstrapped(scratch_site: str) -> dict[str, Any]:
    """First bootstrap and first masters load; the tests below check the state they leave."""
    first = _call(scratch_site, "ct_hooks.projection.bootstrap.run")
    masters = _load_masters(scratch_site)
    return {"bootstrap": first, "masters": masters}


def _load_masters(site: str) -> dict[str, Any]:
    remote = f"/tmp/ct-input-{os.getpid()}.jsonl"  # noqa: S108 - inside the scratch container
    subprocess.run(
        [*COMPOSE, "exec", "-T", "backend", "bash", "-c", f"cat > {remote}"],
        input=FIXTURE.read_bytes(),
        check=True,
        timeout=120,
    )
    try:
        return _call(site, "ct_hooks.projection.masters.run", input_path=remote)
    finally:
        subprocess.run(
            [*COMPOSE, "exec", "-T", "backend", "rm", "-f", remote],
            check=False,
            timeout=120,
        )


def test_bootstrap_counts_are_reported(bootstrapped: dict[str, Any]) -> None:
    counts = bootstrapped["bootstrap"]
    assert set(counts) >= {"created", "updated", "unchanged"}
    assert counts["created"] > 0


def test_bootstrap_twice_no_changes(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    second = _call(scratch_site, "ct_hooks.projection.bootstrap.run")
    assert second["created"] == 0
    assert second["updated"] == 0


def test_fixtures_present(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    assert _read(scratch_site, "Warehouse Type", "name", "Transit") == "Transit"
    assert _read(scratch_site, "Supplier Group", "name", "All Supplier Groups") == (
        "All Supplier Groups"
    )
    assert _read(scratch_site, "Item Group", "name", "All Item Groups") == "All Item Groups"
    assert _read(scratch_site, "UOM", "name", "Nos") == "Nos"


def test_fiscal_years_2017_2019(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    for year in (2017, 2018, 2019):
        assert _read(scratch_site, "Fiscal Year", "year_start_date", str(year)) == (f"{year}-01-01")
        assert _read(scratch_site, "Fiscal Year", "year_end_date", str(year)) == (f"{year}-12-31")


def test_company_and_defaults(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    assert _read(scratch_site, "Company", "default_currency", COMPANY) == "EUR"
    assert _read(scratch_site, "Company", "country", COMPANY) == "Netherlands"
    assert _read(scratch_site, "Company", "default_warehouse", COMPANY) == "Stores - C0"
    assert _read(scratch_site, "Global Defaults", "default_company") == COMPANY
    assert _read(scratch_site, "Global Defaults", "default_currency") == "EUR"
    assert _read(scratch_site, "Global Defaults", "disable_rounded_total") == 1
    assert _read(scratch_site, "System Settings", "time_zone") == "UTC"


def test_settings_values(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    expected = {
        ("Buying Settings", "po_required"): "No",
        ("Buying Settings", "pr_required"): "No",
        ("Buying Settings", "maintain_same_rate"): 0,
        ("Buying Settings", "allow_multiple_items"): 1,
        ("Buying Settings", "supp_master_name"): "Supplier Name",
        ("Accounts Settings", "check_supplier_invoice_uniqueness"): 0,
        ("Accounts Settings", "role_allowed_to_over_bill"): "System Manager",
        ("Stock Settings", "role_allowed_to_over_deliver_receive"): "System Manager",
    }
    for (doctype, fieldname), value in expected.items():
        assert _read(scratch_site, doctype, fieldname) == value, (doctype, fieldname)


def test_setup_complete_for_frappe_and_erpnext(
    scratch_site: str, bootstrapped: dict[str, Any]
) -> None:
    state = _call(scratch_site, "ct_hooks.projection.bootstrap.setup_state")
    assert state == {"erpnext": 1, "frappe": 1}


def test_groups_and_service_user(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    assert _read(scratch_site, "Supplier Group", "parent_supplier_group", "BPI Vendors") == (
        "All Supplier Groups"
    )
    assert _read(scratch_site, "Item Group", "parent_item_group", "BPI Material Groups") == (
        "All Item Groups"
    )
    assert _read(scratch_site, "User", "enabled", "ct-service@ct.localhost") == 1
    assert _read(scratch_site, "User", "user_type", "ct-service@ct.localhost") == "System User"


def test_custom_fields_unique_where_specified(
    scratch_site: str, bootstrapped: dict[str, Any]
) -> None:
    assert _read(scratch_site, "Custom Field", "unique", "Purchase Order-ct_source_key") == 1
    assert _read(scratch_site, "Custom Field", "unique", "Purchase Order-ct_action_id") == 1
    assert _read(scratch_site, "Custom Field", "unique", "Purchase Order Item-ct_source_key") == 0


def test_ct_source_key_unique(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    result = _call(scratch_site, "ct_hooks.projection.bootstrap.selftest")
    assert result["duplicate_refused"] is True
    assert result["empty_keys_ok"] is True


def test_masters_twice_no_changes(scratch_site: str, bootstrapped: dict[str, Any]) -> None:
    assert bootstrapped["masters"]["created"] > 0
    second = _load_masters(scratch_site)
    assert second["created"] == 0
    assert second["updated"] == 0
