"""G5.4 refusal: a cross-role attempt is refused twice.

Once by the service (its permission check refuses before anything is queued, with one audit row),
and once by the ERPNext write guard when the call is made directly with the service key and an
on_behalf_of person who lacks the role (or no person at all). Both refusals leave the invoice as it
was.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ct_actions.states import State
from gate5.conftest import Invoices
from gate5.gate5_support import (
    Live,
    audit_rows,
    invoice_fields,
    outbox_of,
    request,
    run_tag,
)

GUARD_TEXT = "Control Tower write refused"


def _block_call(live: Live, name: str, headers: dict[str, str]) -> Any:
    """A direct call of the hold method, as ErpClient makes it, with the given identity headers."""
    return live.http.post(
        f"/api/resource/Purchase%20Invoice/{name}",
        json={"run_method": "block_invoice", "hold_comment": run_tag("gate5 G5.4 direct")},
        headers={"X-CT-Action-Id": f"act.ct.{uuid4().hex}", **headers},
    )


def test_g5_4_the_service_refuses_a_role_the_person_lacks(
    live: Live, conn, invoices: Invoices
) -> None:
    invoice = invoices.pick()
    name = str(invoice["name"])
    outcome = request(
        live,
        conn,
        "hold_invoice",
        requester="nora.norole",
        approver=None,
        target=name,
        params={"hold_comment": run_tag("gate5 G5.4 service")},
        reason=run_tag("gate5 G5.4 service"),
    )
    assert outcome.state is State.REFUSED
    assert outcome.reason, "the refusal has a fixed reason code"
    assert outbox_of(conn, outcome.action_id) == [], "nothing was queued for ERPNext"
    records = audit_rows(conn, outcome.action_id)
    assert len(records) == 1, "the refusal has exactly one audit row"
    assert records[0]["payload"].get("kind") == "refusal"
    assert invoice_fields(live.http, name).get("on_hold") in (0, None)


def test_g5_4_the_erpnext_guard_refuses_a_direct_call_without_the_role(
    live: Live, invoices: Invoices
) -> None:
    invoice = invoices.pick()
    name = str(invoice["name"])
    before = invoice_fields(live.http, name)
    attempts = {
        "a person who has no role": {"X-CT-On-Behalf-Of": "nora.norole@ct.localhost"},
        "a buyer for a hold (no Accounts role)": {"X-CT-On-Behalf-Of": "ben.buyer@ct.localhost"},
        "no person named at all": {},
    }
    for label, headers in attempts.items():
        response = _block_call(live, name, headers)
        assert response.status_code == 403, f"{label}: ERPNext answered {response.status_code}"
        assert GUARD_TEXT in response.text, f"{label}: the fixed refusal text is returned"

    after = invoice_fields(live.http, name)
    assert int(after.get("on_hold") or 0) == int(before.get("on_hold") or 0) == 0
    assert after.get("modified") == before.get("modified"), "no write reached the invoice"
    assert "gate5 G5.4 direct" not in str(after.get("hold_comment") or "")
