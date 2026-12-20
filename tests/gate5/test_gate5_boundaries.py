"""G5.9 boundaries and G5.10 coverage floor.

G5.9: the logic code (logic/) does not import an HTTP client or the ERPNext side (AST scan), and no
module outside actions/ and erpnext/ct_hooks reaches the ERPNext write client; the service log and
the audit and outbox rows hold no key, secret or password.

G5.10: the coverage of ct_actions has a floor of 85 percent at the root, and ct_actions is in the
measured sources. (`make lint` is run separately by the gate's final check.)
"""

from __future__ import annotations

import ast
import logging
import subprocess
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from ct_actions.states import State
from gate5.conftest import Invoices
from gate5.gate5_support import REPO, Live, drain, request, run_tag, state_of

FORBIDDEN_IMPORTS = frozenset({"httpx", "requests", "frappe", "urllib3", "aiohttp"})
ERP_WRITER = "ct_actions.erp"


def _imported_modules(path: Path) -> Iterator[str]:
    """Every module a file imports, including `from pkg import module` as `pkg.module`."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module
            for alias in node.names:
                yield f"{node.module}.{alias.name}"


def _python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _tracked_python_files() -> list[Path]:
    """The Python files git tracks. Generated trees such as build/ are untracked and never count."""
    listed = subprocess.run(
        ["git", "ls-files"],  # noqa: S607 - fixed argv: git ls-files in the repo root
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return sorted(REPO / name for name in listed.splitlines() if name.endswith(".py"))


def test_g5_9_the_logic_code_imports_no_http_client_or_erpnext_library() -> None:
    logic = REPO / "logic"
    files = _python_files(logic)
    assert files, "the logic package is present"
    offending = {
        str(path.relative_to(REPO)): sorted(
            {m.split(".")[0] for m in _imported_modules(path)} & FORBIDDEN_IMPORTS
        )
        for path in files
    }
    offending = {path: found for path, found in offending.items() if found}
    assert offending == {}, f"logic code imports a client library: {offending}"


def test_g5_9_only_actions_and_the_ct_hooks_reach_the_erpnext_write_client() -> None:
    """Production code outside actions/ and erpnext/ct_hooks does not import the write client.
    Test code is not production code and is not scanned."""
    allowed = ((REPO / "actions").resolve(), (REPO / "erpnext" / "ct_hooks").resolve())
    outside: list[str] = []
    for path in _tracked_python_files():
        resolved = path.resolve()
        if any(resolved.is_relative_to(root) for root in allowed):
            continue
        if "tests" in path.relative_to(REPO).parts or ".venv" in path.parts:
            continue
        if ERP_WRITER in set(_imported_modules(path)):
            outside.append(str(path.relative_to(REPO)))
    assert outside == [], (
        f"a module outside actions/ and ct_hooks imports the write client: {outside}"
    )


def test_g5_9_the_log_audit_and_outbox_hold_no_key_secret_or_password(
    live: Live,
    conn,
    invoices: Invoices,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    invoice = invoices.pick()
    name = str(invoice["name"])
    reason = run_tag("gate5 G5.9 scan")
    outcome = request(
        live,
        conn,
        "hold_invoice",
        requester="ana.clerk",
        approver=None,
        target=name,
        params={"hold_comment": reason},
        reason=reason,
    )
    assert outcome.state is State.ACCEPTED
    drain(live, conn, outcome.action_id)
    assert state_of(conn, outcome.action_id)[0] == "EXECUTED"
    invoices.hold_noted(name)

    secrets = [
        value
        for value in (
            live.creds.key,
            live.creds.secret,
            live.settings.erp_key,
            live.settings.erp_secret,
            live.settings.pg_app_password,
            live.settings.pg_owner_password,
            live.settings.actions_token,
            live.settings.s3_secret_key,
        )
        if value and len(value) >= 8
    ]
    assert secrets, "the scan has the real values to look for"

    stored = conn.execute(
        "SELECT o.payload::text FROM ops.outbox o WHERE o.action_id = %s"
        " UNION ALL SELECT p.payload::text FROM ops.audit_payload p"
        " JOIN ont.audit_record r ON r.id = p.audit_id WHERE r.action_key = %s",
        (outcome.action_id, outcome.action_id),
    ).fetchall()
    conn.commit()
    texts = [str(row[0]) for row in stored] + [caplog.text]
    for secret in secrets:
        assert not any(secret in text for text in texts), "a key, secret or password was logged"


def test_g5_10_ct_actions_is_measured_and_the_root_floor_is_85_percent() -> None:
    config = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    run = config["tool"]["coverage"]["run"]
    report = config["tool"]["coverage"]["report"]
    assert "ct_actions" in run["source"], "ct_actions is in the coverage sources"
    assert int(report["fail_under"]) >= 85, "the root coverage floor is at least 85 percent"
    assert run.get("branch") is True
