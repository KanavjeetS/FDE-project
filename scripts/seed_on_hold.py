"""Seed on-hold test data on learner1 through the action service (owner-approved 20 Dec 2026).

Five submitted, outstanding, not-held purchase invoices, each from a different supplier and each at
most 10,000 EUR, are held with HoldInvoice on behalf of mia.manager (AP_MANAGER). The hold takes the
path Gate 5 takes: the action service pre-check, then the request, then the outbox worker, against
learner1 through the backend container with the learner1 service key. Nothing here writes ERPNext
or the ontology tables directly.

Usage (from the repo root):
  uv run python scripts/seed_on_hold.py            dry run: prints the plan, changes nothing
  uv run python scripts/seed_on_hold.py --apply    holds the invoices through the action path

Re-running is safe: a supplier whose invoice a previous seed still holds is skipped, and only the
missing holds are requested. The chosen invoices are recorded in data/work/seed_on_hold.json.
Undo: release each invoice through the action path (docs/RUNBOOK.md, "Seeded on-hold data").

Nothing here prints a secret. The selection logic below is pure and is unit tested in
tests/test_seed_on_hold.py; the ERPNext and action calls are imported only when --apply runs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

REPO: Final[Path] = Path(__file__).resolve().parents[1]
TESTS: Final[Path] = REPO / "tests"
QUESTIONS: Final[Path] = REPO / "data" / "raw" / "enterprise" / "questions.jsonl"
TARGET: Final[Path] = REPO / "data" / "work" / "gate6" / "target.json"
RECORD: Final[Path] = REPO / "data" / "work" / "seed_on_hold.json"

REASON: Final[str] = "Dev seed: on-hold test data (owner-approved 20 Dec 2026)"
ACTOR: Final[str] = "mia.manager"
SEED_COUNT: Final[int] = 5
CAP_EUR: Final[Decimal] = Decimal("10000")
# The Gate 5 and Gate 6 target invoices are never held by the seed. Both are named here, and the
# Gate 6 target is also read from its file when it exists.
GATE5_TARGETS: Final[frozenset[str]] = frozenset({"ACC-PINV-2026-00765", "ACC-PINV-2026-00766"})
VENDOR_CODE: Final[re.Pattern[str]] = re.compile(r"vendorID_\d+")
# The ERPNext list already narrows to the eligible rows; eligible() checks them again.
LIST_FILTERS: Final[list[Any]] = [
    ["docstatus", "=", 1],
    ["is_return", "=", 0],
    ["outstanding_amount", ">", 0],
    ["on_hold", "=", 0],
    ["grand_total", "<=", 10000],
]
FIELDS: Final[tuple[str, ...]] = (
    "name",
    "supplier",
    "grand_total",
    "outstanding_amount",
    "docstatus",
    "is_return",
    "on_hold",
)


@dataclass(frozen=True)
class Candidate:
    """One ERPNext Purchase Invoice, as far as the selection needs it."""

    name: str
    supplier: str
    grand_total: Decimal
    outstanding: Decimal
    docstatus: int
    is_return: int
    on_hold: int


def candidate_of(row: Mapping[str, Any]) -> Candidate:
    """One ERPNext list row as a Candidate. A missing or non-numeric amount is zero (never held)."""
    return Candidate(
        name=str(row.get("name") or ""),
        supplier=str(row.get("supplier") or ""),
        grand_total=_amount(row.get("grand_total")),
        outstanding=_amount(row.get("outstanding_amount")),
        docstatus=_flag(row.get("docstatus")),
        is_return=_flag(row.get("is_return")),
        on_hold=_flag(row.get("on_hold")),
    )


def _amount(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return Decimal("0")
    return number if number.is_finite() else Decimal("0")


def _flag(value: object) -> int:
    try:
        return int(str(value or 0))
    except ValueError:
        return 0


def preferred_suppliers(questions_text: str) -> list[str]:
    """The supplier codes the question file names, in order of first appearance (no duplicates).

    The on-hold questions should name suppliers the knowledge layer already asks about, so these
    are preferred when the seed picks its five suppliers.
    """
    seen: list[str] = []
    for match in VENDOR_CODE.finditer(questions_text):
        if match.group(0) not in seen:
            seen.append(match.group(0))
    return seen


def eligible(candidate: Candidate, *, excluded: frozenset[str]) -> bool:
    """Submitted, not a return, amount outstanding, not on hold, 0 < total <= 10,000 EUR."""
    return (
        candidate.name != ""
        and candidate.name not in excluded
        and candidate.docstatus == 1
        and candidate.is_return == 0
        and candidate.outstanding > 0
        and candidate.on_hold == 0
        and 0 < candidate.grand_total <= CAP_EUR
    )


def select(
    candidates: Iterable[Candidate],
    *,
    count: int,
    excluded: frozenset[str],
    preferred: Sequence[str] = (),
    covered: frozenset[str] = frozenset(),
) -> list[Candidate]:
    """Up to `count` invoices, one per supplier, none from a supplier in `covered`.

    Suppliers in `preferred` come first, in that order; the rest follow in code order. Within a
    supplier the invoice with the lowest name is chosen, so the same data always gives the same
    plan. Returns fewer than `count` when the eligible suppliers run out.
    """
    if count <= 0:
        return []
    by_supplier: dict[str, Candidate] = {}
    for candidate in sorted(candidates, key=lambda c: c.name):
        if candidate.supplier in covered or not eligible(candidate, excluded=excluded):
            continue
        by_supplier.setdefault(candidate.supplier, candidate)
    ranked = [s for s in preferred if s in by_supplier]
    ranked += sorted(s for s in by_supplier if s not in ranked)
    return [by_supplier[supplier] for supplier in ranked[:count]]


def excluded_names(
    target_file: Mapping[str, Any] | None, recorded: Iterable[str]
) -> frozenset[str]:
    """Invoices the seed never holds: both gate targets, the target file's, and every recorded one.

    Recorded includes the invoices a seed held and that were released since, so a released invoice
    is never held by the seed again.
    """
    names = set(GATE5_TARGETS) | set(recorded)
    if target_file is not None and target_file.get("erp_name"):
        names.add(str(target_file["erp_name"]))
    return frozenset(names)


def record_hold(record: dict[str, Any], kept: list[dict[str, Any]], entry: dict[str, Any]) -> None:
    """Add one newly held invoice to the record and to the held list. Entries are never removed."""
    kept.append(entry)
    record.setdefault("invoices", []).append(entry)


def new_record() -> dict[str, Any]:
    return {"reason": REASON, "actor": ACTOR, "invoices": []}


def still_held(
    record: Mapping[str, Any], current: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The recorded invoices that ERPNext still holds with this seed's comment.

    `current` maps an ERPNext name to its document (only the names of the record are looked up).
    A recorded invoice that was released since is not returned, so it does not count toward the
    five. It stays in the record, and excluded_names keeps it out of the next selection.
    """
    kept: list[dict[str, Any]] = []
    for entry in record.get("invoices", []):
        doc = current.get(str(entry.get("erp_name", "")))
        if doc is None:
            continue
        if _flag(doc.get("on_hold")) == 1 and doc.get("hold_comment") == REASON:
            kept.append(dict(entry))
    return kept


def plan_lines(
    picks: Sequence[Candidate], kept: Sequence[Mapping[str, Any]], wanted: int
) -> list[str]:
    lines = [f"already held by a previous seed: {len(kept)}"]
    for entry in kept:
        lines.append(f"  kept    {entry.get('erp_name')}  {entry.get('supplier')}")
    lines.append(f"to hold now: {len(picks)} (wanted {wanted})")
    for pick in picks:
        lines.append(
            f"  hold    {pick.name}  {pick.supplier}  {pick.grand_total} EUR"
            f"  outstanding {pick.outstanding}"
        )
    return lines


def _load_record(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return new_record()
    data = json.loads(path.read_text(encoding="utf-8"))
    return (
        data if isinstance(data, dict) and isinstance(data.get("invoices"), list) else new_record()
    )


def _write_record(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _target_file() -> dict[str, Any] | None:
    if not TARGET.is_file():
        return None
    data = json.loads(TARGET.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def _organisation(owner: Any, configured: str) -> str:
    """The organisation the actions are written for, as Gate 5 picks it."""
    present = {str(row[0]) for row in owner.execute("SELECT id FROM ont.organization").fetchall()}
    owner.rollback()
    if configured in present:
        return configured
    owning = owner.execute(
        "SELECT org_id FROM ont.purchase_order GROUP BY org_id ORDER BY count(*) DESC LIMIT 1"
    ).fetchone()
    owner.rollback()
    if owning is None:
        raise SystemExit("the dev database holds no organisation for the actions")
    return str(owning[0])


def _apply(
    picks: Sequence[Candidate],
    kept: list[dict[str, Any]],
    record: dict[str, Any],
    settings: Mapping[str, str],
    org_configured: str,
) -> int:
    """Hold each pick through the action path. Returns 0 when every pick was held and verified."""
    # Imported here so the pure logic above imports without the stack.
    sys.path.insert(0, str(TESTS))
    from gate5.gate5_support import (
        Live,
        audit_rows,
        comments_of,
        container_id,
        credentials_of,
        drain,
        erp_client,
        erp_http,
        read_doc,
        request,
        settings_for,
        state_of,
    )

    from ct_actions import precheck
    from ct_actions.authority import ActionType
    from ct_actions.catalogue import REGISTRY
    from ct_actions.db import connect_actions, connect_owner

    container = container_id()
    creds = credentials_of(settings)
    cfg = settings_for(settings)
    owner = connect_owner(cfg)
    try:
        org_id = _organisation(owner, org_configured)
    finally:
        owner.close()
    http = erp_http(creds, container)
    erp = erp_client(cfg, container)
    live = Live(
        settings=cfg,
        base=settings,
        creds=creds,
        container=container,
        erp=erp,
        http=http,
        org_id=org_id,
    )
    conn = connect_actions(cfg)
    failures = 0
    try:
        for pick in picks:
            verdict = precheck.check(
                conn,
                erp,
                REGISTRY,
                ActionType.HOLD_INVOICE,
                requester=ACTOR,
                approver=None,
                target=pick.name,
                params={},
                reason=REASON,
                action_id=f"precheck.seed-on-hold.{pick.name}",
            )
            if not verdict.ok:
                print(f"refused by pre-check  {pick.name}  {verdict.reason_code}")
                failures += 1
                continue
            outcome = request(
                live,
                conn,
                "hold_invoice",
                requester=ACTOR,
                approver=None,
                target=pick.name,
                reason=REASON,
                params={},
            )
            if outcome.state.value != "ACCEPTED":
                print(f"refused by service    {pick.name}  {outcome.reason}")
                failures += 1
                continue
            drain(live, conn, outcome.action_id)
            state, _ = state_of(conn, outcome.action_id)
            doc = read_doc(http, "Purchase Invoice", pick.name) or {}
            on_hold = int(doc.get("on_hold") or 0) == 1 and doc.get("hold_comment") == REASON
            comment = any(
                REASON in str(c.get("content", ""))
                for c in comments_of(http, "Purchase Invoice", pick.name)
            )
            audits = len(audit_rows(conn, outcome.action_id))
            ok = state == "EXECUTED" and on_hold and comment and audits > 0
            print(
                f"{'held' if ok else 'NOT VERIFIED'}  {pick.name}  {pick.supplier}  "
                f"action {outcome.action_id}  state {state}  audit {audits}  comment {comment}"
            )
            if not ok:
                failures += 1
                continue
            record_hold(
                record,
                kept,
                {
                    "erp_name": pick.name,
                    "supplier": pick.supplier,
                    "grand_total": str(pick.grand_total),
                    "action_id": outcome.action_id,
                    "held_at": datetime.now(UTC).isoformat(timespec="seconds"),
                },
            )
            _write_record(RECORD, record)
    finally:
        conn.close()
        erp.close()
        http.close()
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/seed_on_hold.py")
    parser.add_argument("--apply", action="store_true", help="hold the invoices (default: dry run)")
    args = parser.parse_args(argv)

    # The env helpers come from the Gate 5 and Gate 6 support modules, which put tests/ on the path.
    sys.path.insert(0, str(TESTS))
    from gate5.gate5_support import read_doc, rows
    from gate6.support import erp_session, read_settings

    settings = read_settings()
    record = _load_record(RECORD)
    recorded = [str(entry.get("erp_name", "")) for entry in record.get("invoices", [])]

    _, http = erp_session(settings)
    try:
        current = {name: read_doc(http, "Purchase Invoice", name) or {} for name in recorded}
        kept = still_held(record, current)
        listed = rows(http, "Purchase Invoice", LIST_FILTERS, list(FIELDS))
        if len(listed) >= 500:
            raise SystemExit("ERPNext returned 500 or more invoices: the seed reads one page only")
    finally:
        http.close()

    excluded = excluded_names(_target_file(), recorded)
    wanted = max(SEED_COUNT - len(kept), 0)
    covered = frozenset(str(entry.get("supplier", "")) for entry in kept)
    questions_text = QUESTIONS.read_text(encoding="utf-8") if QUESTIONS.is_file() else ""
    picks = select(
        (candidate_of(row) for row in listed),
        count=wanted,
        excluded=excluded,
        preferred=preferred_suppliers(questions_text),
        covered=covered,
    )
    for line in plan_lines(picks, kept, SEED_COUNT):
        print(line)
    if len(picks) < wanted:
        print(f"only {len(picks)} eligible invoices from distinct suppliers: fewer than wanted")
    if not args.apply:
        print("dry run: nothing held. Re-run with --apply to hold them.")
        return 0 if len(picks) >= wanted else 2
    if wanted == 0:
        print("nothing to do: the seed already holds its invoices")
        return 0
    if not picks:
        return 2

    org_configured = (settings.get("CT_ORG_IDS") or "").split(",")[0].strip()
    status = _apply(picks, kept, record, settings, org_configured)
    print(f"held by this seed: {len(kept)} of {SEED_COUNT}; record {RECORD}")
    return 0 if status == 0 and len(kept) >= SEED_COUNT else 1


if __name__ == "__main__":
    raise SystemExit(main())
