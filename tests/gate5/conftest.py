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
    OVER_TEN_K,
    RUN,
    SITE,
    Cleanup,
    Live,
    container_id,
    credentials_of,
    drain,
    erp_client,
    erp_http,
    org_of,
    read_doc,
    release_held,
    request,
    rows,
    run_tag,
    settings_for,
    state_of,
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
# The second AP manager a release above 10,000 EUR needs (the dev authority table).
SECOND_MANAGER_FOR_CLEANUP: str = "mo.manager2"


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
        """Release every invoice this run held, through the action path (release_invoice), so
        ERPNext and ont.invoice change together. When the action path does not release an invoice,
        ERPNext is unblocked directly and ont.invoice is cleared to match (test-only cleanup).
        Raises when an invoice is still out of step, naming it, so drift is never left silently."""
        cleanup = Cleanup(
            erp_held=self._erp_held,
            release_action=self._release_action,
            unblock=self._unblock,
            ont_held=self._ont_held,
            clear_ont=self._clear_ont,
        )
        names, self.held = list(self.held), []
        drift = release_held(names, cleanup)
        if drift:
            raise AssertionError(f"gate5 cleanup left ERPNext and ont.invoice out of step: {drift}")

    def _erp_held(self, name: str) -> bool:
        doc = read_doc(self.live.http, "Purchase Invoice", name)
        return doc is not None and int(doc.get("on_hold") or 0) == 1

    def _grand_total(self, name: str) -> float:
        for row in self.candidates:
            if str(row["name"]) == name:
                return float(row["grand_total"] or 0)
        doc = read_doc(self.live.http, "Purchase Invoice", name)
        return float((doc or {}).get("grand_total") or 0)

    def _release_action(self, name: str) -> bool:
        """release_invoice as the AP manager (and the second one above 10,000 EUR): EXECUTED?"""
        second = SECOND_MANAGER_FOR_CLEANUP if self._grand_total(name) > OVER_TEN_K else None
        conn = self.live.conn()
        try:
            outcome = request(
                self.live,
                conn,
                "release_invoice",
                requester=MANAGER_FOR_CLEANUP,
                approver=MANAGER_FOR_CLEANUP,
                target=name,
                reason=run_tag("gate5 cleanup release"),
                params={"second_approver": second},
            )
            if outcome.state != "ACCEPTED":
                return False
            drain(self.live, conn, outcome.action_id)
            return state_of(conn, outcome.action_id)[0] == "EXECUTED"
        except Exception:  # the fallback below releases it; the cleanup must go on
            return False
        finally:
            conn.close()

    def _unblock(self, name: str) -> None:
        self.live.erp.run_doc_method(
            "Purchase Invoice",
            name,
            "unblock_invoice",
            {},
            on_behalf_of=MANAGER_FOR_CLEANUP,
            action_id=f"act.ct.gate5-cleanup-{RUN}",
        )

    def _ont_held(self, name: str) -> bool | None:
        owner = connect_owner(self.live.settings)
        try:
            row = owner.execute(
                "SELECT on_hold FROM ont.invoice WHERE erp_name = %s AND org_id = %s",
                (name, self.live.org_id),
            ).fetchone()
            owner.rollback()
        finally:
            owner.close()
        return None if row is None else bool(row[0])

    def _clear_ont(self, name: str) -> None:
        """ont.invoice.on_hold = false, as the owner login: only after ERPNext shows the invoice
        released, so ont matches ERPNext (unblock_invoice leaves the hold comment; so does this)."""
        owner = connect_owner(self.live.settings)
        try:
            owner.execute(
                "UPDATE ont.invoice SET on_hold = false WHERE erp_name = %s AND org_id = %s",
                (name, self.live.org_id),
            )
            owner.commit()
        finally:
            owner.close()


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
