"""Fixtures for the Gate 5 acceptance suite (Phase 5, task 5.8).

The live fixture needs the running stack (the dev database, the ERPNext backend container) and the
learner1 service key in .env. It skips with a reason when one of them is missing, and fails when
ERPNext refuses the key. Settings come from the root tests/conftest.py (.env, then the environment).
Run with `--tb=short` (make gate5 does): a failed login must never print a connection string.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest

from ct_actions.db import connect_owner
from ct_actions.seed import seed_authority
from gate5.gate5_support import (
    AUTHORITY,
    RUN,
    SITE,
    Live,
    container_id,
    credentials_of,
    erp_client,
    erp_http,
    org_of,
    read_doc,
    rows,
    settings_for,
)

# Invoices of learner1 that the suite may hold: submitted, unpaid, not returns, not on hold.
CANDIDATE_FILTERS: list[Any] = [
    ["docstatus", "=", 1],
    ["is_return", "=", 0],
    ["outstanding_amount", ">", 0],
    ["on_hold", "=", 0],
]
CANDIDATE_FIELDS: list[str] = ["name", "grand_total", "outstanding_amount", "supplier"]
MANAGER_FOR_CLEANUP: str = "mia.manager"


def _organisation(owner: psycopg.Connection[tuple[object, ...]], configured: str) -> str:
    """The organisation the actions are logged under: CT_ORG_IDS when the database holds it, else
    the organisation that owns the purchase orders of the dev data (ont.action has a foreign key to
    ont.organization). The fallback is reported by the test that uses it, not hidden."""
    present = {str(row[0]) for row in owner.execute("SELECT id FROM ont.organization").fetchall()}
    if configured and configured in present:
        return configured
    owning = owner.execute(
        "SELECT org_id FROM ont.purchase_order GROUP BY org_id ORDER BY count(*) DESC LIMIT 1"
    ).fetchone()
    if owning is None:
        pytest.skip("the dev database holds no organisation for the actions")
    return str(owning[0])


@pytest.fixture(scope="session")
def live(settings: dict[str, str]) -> Iterator[Live]:
    """The service and ERPNext for the whole session: one ErpClient, one raw client, one seed."""
    creds = credentials_of(settings)
    if not creds.key or not creds.secret:
        pytest.skip("the learner1 service key is not in .env: run make gate5-setup after reset")
    try:
        container = container_id()
    except RuntimeError as exc:
        pytest.skip(f"{exc}: stack not up")
    cfg = settings_for(settings)
    if not cfg.pg_app_password or not cfg.pg_owner_password:
        pytest.skip("PG_APP_PASSWORD and PG_PASSWORD are needed: run make env")
    try:
        owner = connect_owner(cfg)
    except psycopg.OperationalError:
        pytest.skip("Postgres is not reachable or refused the login: run make up-core and make env")
    try:
        org_id = _organisation(owner, org_of(settings))
        seed_authority(owner, AUTHORITY)
        owner.commit()
    finally:
        owner.close()
    http = erp_http(creds, container)
    erp = erp_client(cfg, container)
    if read_doc(http, "User", "ct-service@ct.localhost") is None:
        http.close()
        erp.close()
        pytest.fail(f"ERPNext site {SITE} does not hold the service user, or refuses its key")
    handle = Live(
        settings=cfg,
        base=settings,
        creds=creds,
        container=container,
        erp=erp,
        http=http,
        org_id=org_id,
    )
    try:
        yield handle
    finally:
        handle.close()


@pytest.fixture
def conn(live: Live) -> Iterator[Any]:
    """One application connection for one test (the service role, as in production)."""
    connection = live.conn()
    try:
        yield connection
    finally:
        connection.close()


@dataclass
class Invoices:
    """Hands out learner1 invoices, each to one test only, and releases every hold at the end."""

    live: Live
    candidates: list[dict[str, Any]]
    taken: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)

    def pick(self, *, over_ten_k: bool = False) -> dict[str, Any]:
        """The next invoice that no test has taken, above or below 10,000 EUR as asked."""
        for row in self.candidates:
            name = str(row["name"])
            if name in self.taken:
                continue
            total = float(row["grand_total"] or 0)
            if (total > 10_000.0) != over_ten_k:
                continue
            self.taken.append(name)
            return row
        kind = "over 10,000 EUR" if over_ten_k else "10,000 EUR or less"
        pytest.skip(f"learner1 has no free submitted invoice {kind}: create one as a fixture")

    def hold_noted(self, name: str) -> None:
        if name not in self.held:
            self.held.append(name)

    def release_all(self) -> None:
        """Release every invoice this run held (test-only cleanup; ERPNext's own method)."""
        for name in self.held:
            doc = read_doc(self.live.http, "Purchase Invoice", name)
            if doc is not None and int(doc.get("on_hold") or 0) == 1:
                self.live.erp.run_doc_method(
                    "Purchase Invoice",
                    name,
                    "unblock_invoice",
                    {},
                    on_behalf_of=MANAGER_FOR_CLEANUP,
                    action_id=f"act.ct.gate5-cleanup-{RUN}",
                )
        self.held.clear()


@pytest.fixture(scope="session")
def invoices(live: Live) -> Iterator[Invoices]:
    """The invoices of learner1 that are free to hold, read once for the whole session."""
    found = rows(live.http, "Purchase Invoice", CANDIDATE_FILTERS, CANDIDATE_FIELDS)
    if not found:
        pytest.skip(f"{SITE} has no submitted, unpaid, unheld invoice")
    pool = Invoices(live=live, candidates=sorted(found, key=lambda row: str(row["name"])))
    try:
        yield pool
    finally:
        pool.release_all()
