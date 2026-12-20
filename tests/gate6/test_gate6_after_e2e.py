"""G6.2: after the browser run, ERPNext and the audit chain agree (PHASE_6_PLAN section 2).

Run after web/e2e/gate6-triage-hold-release.spec.ts, which writes data/work/gate6/e2e.json with the
exception, the invoice and the three action ids. Checks: the invoice is not on hold in ERPNext; it
carries two Control Tower comments, one for the hold and one for the release; the hold, the release
and the triage each have a finished action row and at least one audit record; the owner is the
triaging user; and verify_chain() passes over the whole audit chain.
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx

from .support import Connection, comments_of, read_doc

CT_COMMENT_PREFIX = "Control Tower action"
MANAGER = "mia.manager"


def _action_of(conn: Connection, of_action_id: str) -> str:
    row = conn.execute(
        "SELECT action_id FROM ops.webhook_request WHERE of_action_id = %s", (of_action_id,)
    ).fetchone()
    conn.rollback()
    assert row is not None, "a browser action id has no row in ops.webhook_request"
    return str(row[0])


def _text(html_text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", html_text)).strip()


def _state_of(conn: Connection, action_id: str) -> str | None:
    row = conn.execute("SELECT state FROM ont.action WHERE id = %s", (action_id,)).fetchone()
    conn.rollback()
    return None if row is None else str(row[0])


def test_g6_2_erp_and_audit_agree(
    owner: Connection,
    erp: httpx.Client,
    target: dict[str, Any],
    e2e_record: dict[str, Any],
) -> None:
    from ct_actions.audit_writer import verify_chain

    name = str(e2e_record["erp_name"])
    assert name == str(target["erp_name"]), "the browser run and the target name different invoices"

    doc = read_doc(erp, "Purchase Invoice", name)
    assert doc is not None, "the invoice is not in ERPNext"
    assert int(doc.get("on_hold") or 0) == 0, "ERPNext still holds the invoice after the release"

    hold = _action_of(owner, str(e2e_record["hold_of_action_id"]))
    release = _action_of(owner, str(e2e_record["release_of_action_id"]))
    triage = str(e2e_record["triage_action_id"])
    for label, action_id in (("hold", hold), ("release", release), ("triage", triage)):
        assert _state_of(owner, action_id) == "EXECUTED", f"the {label} action is not EXECUTED"

    # ERPNext stores a Comment as HTML (<p>...</p>): compare the text, not the markup.
    plain = [
        _text(str(comment.get("content", "")))
        for comment in comments_of(erp, "Purchase Invoice", name)
    ]
    texts = [text for text in plain if text.startswith(CT_COMMENT_PREFIX)]
    assert len(texts) == 2, (
        f"expected two Control Tower comments on the invoice, found {len(texts)}"
    )
    holds = [text for text in texts if "held for " in text]
    releases = [text for text in texts if ": released" in text]
    assert len(holds) == 1, "expected exactly one hold comment"
    assert len(releases) == 1, "expected exactly one release comment"
    assert str(e2e_record["hold_reason"]) in holds[0], (
        "the hold comment does not carry the hold reason"
    )

    for label, action_id in (("hold", hold), ("release", release), ("triage", triage)):
        row = owner.execute(
            "SELECT count(*) FROM ont.audit_record WHERE action_key = %s", (action_id,)
        ).fetchone()
        owner.rollback()
        count = int(row[0]) if row is not None else 0
        assert count >= 1, f"no audit record for the {label} action"

    owner_row = owner.execute(
        "SELECT owner FROM ops.exception_triage WHERE exception_id = %s",
        (str(e2e_record["exception_id"]),),
    ).fetchone()
    owner.rollback()
    assert owner_row is not None and str(owner_row[0]) == MANAGER, (
        "the triage owner is not the manager"
    )

    chain = verify_chain(owner)
    owner.rollback()
    assert chain.ok, f"the audit chain breaks at row index {chain.first_bad}"
