"""The sampler: 1,500 whole purchase orders, stratified (Phase 3, task 3.17; spec section 5.2, D1).

It writes data/work/sample.jsonl (one manifest line per PO, sorted by key), its sha256 and a
summary.
The window rules are window.py (shared with the projection). Same inputs give the same bytes: the
draw is synth.common.draw, and nothing reads the clock into the output. The seed is never printed or
stored; only its fingerprint is.

The population is the BPI purchase orders of the rule company whose every item has a quantity and a
value above zero, created in [2018-01-01, cutover) inside the window. A forced PO (plant_force.txt,
written by the planter) is always in the sample, and its share of the quota comes from its stratum.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final
from uuid import uuid4

import psycopg

from ct_loader import runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts
from ct_loader.settings import REPO_ROOT, RuleSettings
from ct_loader.settings import load as load_settings
from ct_loader.synth.common import draw, fingerprint
from ct_loader.window import Decision, decide_gr, decide_inv, decide_pay, decide_po

VERSION: Final = "1"
GENERATOR: Final = "sample"
STEP: Final = "sample"
DEFAULT_SIZE: Final = 1500
DEFAULT_SEED: Final = "20261213"
SEED_ENV: Final = "CT_SAMPLE_SEED"
FIRST_CREATED: Final[datetime] = datetime(2018, 1, 1, tzinfo=UTC)
UNSPECIFIED: Final = "UNSPECIFIED"
THREE_WAY_FLOWS: Final[frozenset[str]] = frozenset(
    {"THREE_WAY_INV_AFTER_GR", "THREE_WAY_INV_BEFORE_GR"}
)
WORK_DIR: Final[Path] = REPO_ROOT / "data" / "work"
FORCED_NAME: Final = "plant_force.txt"
FORCED_SHA_NAME: Final = "plant_force.sha256"
JSONL_NAME: Final = "sample.jsonl"
SHA_NAME: Final = "sample.sha256"
SUMMARY_NAME: Final = "sample_summary.json"

type Stratum = tuple[str, str]


class SampleError(RuntimeError):
    """A refusal with the exit code the command line returns (2 unless stated)."""

    def __init__(self, message: str, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class ForcedOutsideError(SampleError):
    """Forced POs that are not in the population: exit 3, with the count."""

    def __init__(self, count: int) -> None:
        super().__init__(f"{count} forced PO(s) are outside the population", exit_code=3)
        self.count = count


@dataclass(frozen=True)
class PoRow:
    """One purchase order of the population. `flow` and `spend` are the stratum."""

    key: str
    document_no: str
    flow: str
    spend: str
    items: int
    created_at: datetime

    @property
    def stratum(self) -> Stratum:
        return (self.flow, self.spend)


@dataclass(frozen=True)
class ItemFact:
    id: str
    flow: str
    quantity: int | None


@dataclass(frozen=True)
class GrFact:
    key: str
    item_id: str
    event_id: str
    posted_at: datetime
    ts_quality: str
    quantity: int | None


@dataclass(frozen=True)
class InvFact:
    key: str
    item_id: str
    event_id: str
    posted_at: datetime
    ts_quality: str
    status: str
    amount: Decimal


@dataclass(frozen=True)
class PayFact:
    key: str
    invoice_key: str
    event_id: str
    cleared_at: datetime
    ts_quality: str
    amount: Decimal


@dataclass(frozen=True)
class PoFacts:
    """The ont rows of one PO that the window rules read."""

    items: tuple[ItemFact, ...] = ()
    grs: tuple[GrFact, ...] = ()
    invs: tuple[InvFact, ...] = ()
    pays: tuple[PayFact, ...] = ()


@dataclass(frozen=True)
class PoEval:
    expected: dict[str, int]
    skipped: dict[str, dict[str, int]]
    open_po: bool
    unpaid_invoices: int


@dataclass(frozen=True)
class Rendered:
    jsonl: bytes
    sha256: str
    summary: dict[str, object]


def utc_day(ts: datetime) -> date:
    return ts.astimezone(UTC).date()


def default_seed() -> str:
    return os.environ.get(SEED_ENV) or DEFAULT_SEED


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- allocation and selection (pure) ---------------------------------------------------------------


def allocate(
    strata: Mapping[Stratum, int], n: int, forced: Mapping[Stratum, int]
) -> dict[Stratum, int]:
    """The non-forced draws per stratum: largest remainder on the population shares, then the
    forced POs are subtracted, and any excess is taken from the largest draws (ties by key)."""
    total = sum(strata.values())
    if n < 0 or n > total:
        raise SampleError(f"size {n} is outside the population of {total}")
    forced_total = sum(forced.values())
    if forced_total > n:
        raise SampleError(f"{forced_total} forced POs do not fit in a sample of {n}")
    if total == 0:
        return {stratum: 0 for stratum in strata}
    base = {stratum: n * count // total for stratum, count in strata.items()}
    leftover = n - sum(base.values())
    by_remainder = sorted(strata, key=lambda s: (-(n * strata[s] % total), s))
    for stratum in by_remainder[:leftover]:
        base[stratum] += 1
    picks = {stratum: max(0, base[stratum] - forced.get(stratum, 0)) for stratum in strata}
    excess = forced_total + sum(picks.values()) - n
    while excess > 0:
        taken = min(picks, key=lambda s: (-picks[s], s))
        picks[taken] -= 1
        excess -= 1
    return picks


def select(pop: Sequence[PoRow], seed: str, n: int, forced: frozenset[str]) -> list[PoRow]:
    """The sample: every forced PO, plus the first draws of each stratum in draw order."""
    by_key = {row.key: row for row in pop}
    outside = [key for key in forced if key not in by_key]
    if outside:
        raise ForcedOutsideError(len(outside))
    strata: dict[Stratum, list[PoRow]] = {}
    for row in pop:
        strata.setdefault(row.stratum, []).append(row)
    counts = {stratum: len(rows) for stratum, rows in strata.items()}
    forced_per = Counter(by_key[key].stratum for key in forced)
    picks = allocate(counts, n, dict(forced_per))
    chosen = [by_key[key] for key in sorted(forced)]
    for stratum in sorted(strata):
        free = [row for row in strata[stratum] if row.key not in forced]
        free.sort(key=lambda row: (draw(seed, GENERATOR, VERSION, row.key), row.key))
        chosen.extend(free[: picks[stratum]])
    return sorted(chosen, key=lambda row: row.key)


# -- window decisions per PO (pure) ----------------------------------------------------------------


def evaluate_po(po: PoRow, facts: PoFacts, settings: RuleSettings) -> PoEval:
    """Apply the window rules to the PO's goods receipts, invoices and payments (spec 5.1)."""
    cutover = settings.cutover
    po_date = utc_day(po.created_at)
    qty_by_item = {item.id: item.quantity for item in facts.items}

    gr_included = 0
    gr_skipped: Counter[str] = Counter()
    gr_by_item: dict[str, list[Decision]] = {}
    for gr in sorted(facts.grs, key=lambda g: (g.posted_at, g.event_id)):
        decision = decide_gr(gr.posted_at, gr.ts_quality, gr.quantity, po_date, True, cutover)
        gr_by_item.setdefault(gr.item_id, []).append(decision)
        if decision.include:
            gr_included += 1
        else:
            gr_skipped[decision.reason] += 1

    inv_by_key = {inv.key: inv for inv in facts.invs}
    inv_decisions: dict[str, Decision] = {}
    inv_po = 0
    inv_no_po = 0
    inv_skipped: Counter[str] = Counter()
    for inv in sorted(facts.invs, key=lambda v: (v.posted_at, v.event_id)):
        decision = decide_inv(
            inv.posted_at,
            inv.ts_quality,
            inv.status,
            inv.amount,
            qty_by_item.get(inv.item_id) or 0,
            po_date,
            True,
            cutover,
        )
        inv_decisions[inv.key] = decision
        if not decision.include:
            inv_skipped[decision.reason] += 1
        elif decision.po_link:
            inv_po += 1
        else:
            inv_no_po += 1

    remaining = {inv.key: inv.amount for inv in facts.invs}
    pay_included = 0
    pay_skipped: Counter[str] = Counter()
    paid: set[str] = set()
    after_cutover: set[str] = set()
    for pay in sorted(facts.pays, key=lambda p: (p.cleared_at, p.event_id)):
        invoice = inv_by_key.get(pay.invoice_key)
        inv_decision = inv_decisions.get(pay.invoice_key)
        inv_included = inv_decision is not None and inv_decision.include
        inv_ts = invoice.posted_at if invoice is not None else pay.cleared_at
        left = remaining.get(pay.invoice_key, Decimal(0))
        decision = decide_pay(
            pay.cleared_at, pay.ts_quality, pay.amount, inv_included, inv_ts, left, cutover
        )
        if decision.include and decision.amount is not None:
            pay_included += 1
            paid.add(pay.invoice_key)
            remaining[pay.invoice_key] = left - decision.amount
        else:
            pay_skipped[decision.reason] += 1
            if decision.reason == "after_cutover":
                after_cutover.add(pay.invoice_key)

    unpaid = [
        key
        for key, decision in inv_decisions.items()
        if decision.include and (key not in paid or key in after_cutover)
    ]
    open_po = any(
        item.flow in THREE_WAY_FLOWS
        and (
            not gr_by_item.get(item.id)
            or any(d.reason == "after_cutover" for d in gr_by_item[item.id])
        )
        for item in facts.items
    )
    return PoEval(
        expected={
            "gr": gr_included,
            "inv_po": inv_po,
            "inv_no_po": inv_no_po,
            "pay": pay_included,
        },
        skipped={
            "gr": dict(sorted(gr_skipped.items())),
            "inv": dict(sorted(inv_skipped.items())),
            "pay": dict(sorted(pay_skipped.items())),
        },
        open_po=open_po,
        unpaid_invoices=len(unpaid),
    )


def _evaluate_all(
    pos: Sequence[PoRow], facts: Mapping[str, PoFacts], settings: RuleSettings
) -> list[tuple[PoRow, PoEval]]:
    ordered = sorted(pos, key=lambda row: row.key)
    return [(po, evaluate_po(po, facts.get(po.key, PoFacts()), settings)) for po in ordered]


def _manifest_line(po: PoRow, evaluated: PoEval) -> dict[str, object]:
    return {
        "po": po.key,
        "document_no": po.document_no,
        "flow": po.flow,
        "spend": po.spend,
        "items": po.items,
        "created_at": _iso(po.created_at),
        "expected": dict(evaluated.expected),
        "skipped": {group: dict(counts) for group, counts in evaluated.skipped.items()},
    }


def build_manifest(
    pos: Sequence[PoRow], facts: Mapping[str, PoFacts], settings: RuleSettings
) -> list[dict[str, object]]:
    return [_manifest_line(po, ev) for po, ev in _evaluate_all(pos, facts, settings)]


def render(
    pos: Sequence[PoRow],
    population_size: int,
    strata_population: Mapping[Stratum, int],
    facts: Mapping[str, PoFacts],
    settings: RuleSettings,
    seed: str,
) -> Rendered:
    """The bytes of sample.jsonl and the summary. Pure: no file and no database."""
    evaluated = _evaluate_all(pos, facts, settings)
    lines = [
        json.dumps(_manifest_line(po, ev), sort_keys=True, separators=(",", ":")) + "\n"
        for po, ev in evaluated
    ]
    body = "".join(lines).encode("ascii")
    sample_counts = Counter(po.stratum for po, _ in evaluated)
    strata_keys = sorted(set(strata_population) | set(sample_counts))
    summary: dict[str, object] = {
        "version": VERSION,
        "seed_fingerprint": fingerprint(seed),
        "size": len(evaluated),
        "items": sum(po.items for po, _ in evaluated),
        "population": population_size,
        "strata": [
            {
                "flow": flow,
                "spend": spend,
                "population": strata_population.get((flow, spend), 0),
                "sample": sample_counts.get((flow, spend), 0),
            }
            for flow, spend in strata_keys
        ],
        "live_window": {
            "open_pos": sum(1 for _, ev in evaluated if ev.open_po),
            "unpaid_invoices": sum(ev.unpaid_invoices for _, ev in evaluated),
        },
        "cutover": _iso(settings.cutover),
        "company": settings.company,
    }
    return Rendered(jsonl=body, sha256=hashlib.sha256(body).hexdigest(), summary=summary)


def write_outputs(work: Path, rendered: Rendered) -> TableCounts:
    """Write the three files. The count is per line: inserted, unchanged or updated."""
    work.mkdir(parents=True, exist_ok=True)
    path = work / JSONL_NAME
    previous = path.read_bytes() if path.exists() else None
    path.write_bytes(rendered.jsonl)
    (work / SHA_NAME).write_text(f"{rendered.sha256}  {JSONL_NAME}\n", encoding="utf-8")
    summary = json.dumps(rendered.summary, sort_keys=True, indent=2) + "\n"
    (work / SUMMARY_NAME).write_text(summary, encoding="utf-8")
    lines = rendered.jsonl.count(b"\n")
    if previous is None:
        return TableCounts(inserted=lines, updated=0, unchanged=0)
    if previous == rendered.jsonl:
        return TableCounts(inserted=0, updated=0, unchanged=lines)
    return TableCounts(inserted=0, updated=lines, unchanged=0)


def read_forced(path: Path, sha_path: Path) -> frozenset[str]:
    """The forced PO keys, after the sha256 check against the sidecar (spec 5.2)."""
    if not path.exists() or not sha_path.exists():
        raise SampleError(f"{FORCED_NAME} is missing: run the planter, or pass --no-force")
    raw = path.read_bytes()
    words = sha_path.read_text(encoding="utf-8").split()
    expected = words[0] if words else ""
    if expected != hashlib.sha256(raw).hexdigest():
        raise SampleError(f"{FORCED_NAME} does not match its sha256 sidecar")
    return frozenset(line.strip() for line in raw.decode("utf-8").splitlines() if line.strip())


# -- database reads --------------------------------------------------------------------------------

Conn = psycopg.Connection[tuple[object, ...]]

POPULATION_SQL: Final = """
SELECT po.id, po.document_no, i.id, i.flow_type, i.spend_area, i.quantity, i.net_value_eur
FROM ont.purchase_order AS po
JOIN ont.po_item AS i ON i.purchase_order_id = po.id
WHERE (po.company = %(company)s OR po.id = ANY(%(forced)s))
  AND po._src_system = 'bpi' AND po.status <> 'CANCELLED'
"""

CREATED_SQL: Final = """
SELECT DISTINCT ON (i.purchase_order_id)
       i.purchase_order_id, ev.occurred_at, ev.ts_quality
FROM ont.po_item AS i
JOIN ont.purchase_order AS po ON po.id = i.purchase_order_id
JOIN ont.event_object AS eo ON eo.object_key = i.id AND eo.qualifier = 'item'
JOIN ont.process_event AS ev ON ev.id = eo.event_id
WHERE (po.company = %(company)s OR po.id = ANY(%(forced)s))
  AND po._src_system = 'bpi' AND po.status <> 'CANCELLED'
  AND ev.activity = 'Create Purchase Order Item'
ORDER BY i.purchase_order_id, ev.occurred_at, ev._src_record_id COLLATE "C"
"""

ITEMS_SQL: Final = """
SELECT i.purchase_order_id, i.id, i.flow_type, i.quantity
FROM ont.po_item AS i
WHERE i.purchase_order_id = ANY(%(po)s)
"""

GR_SQL: Final = """
SELECT i.purchase_order_id, g.id, g.po_item_id, g._src_record_id, g.posted_at, g.quantity,
       ev.ts_quality
FROM ont.goods_receipt AS g
JOIN ont.po_item AS i ON i.id = g.po_item_id
JOIN ont.process_event AS ev ON ev._src_system = g._src_system
                            AND ev._src_record_id = g._src_record_id
WHERE i.purchase_order_id = ANY(%(po)s)
"""

INV_SQL: Final = """
SELECT i.purchase_order_id, v.id, v.po_item_id, v._src_record_id, v.posted_at, v.status,
       v.amount_eur, ev.ts_quality
FROM ont.invoice AS v
JOIN ont.po_item AS i ON i.id = v.po_item_id
JOIN ont.process_event AS ev ON ev._src_system = v._src_system
                            AND ev._src_record_id = v._src_record_id
WHERE i.purchase_order_id = ANY(%(po)s)
"""

PAY_SQL: Final = """
SELECT i.purchase_order_id, p.invoice_id, p.id, p._src_record_id, p.cleared_at, p.amount_eur,
       ev.ts_quality
FROM ont.payment AS p
JOIN ont.invoice AS v ON v.id = p.invoice_id
JOIN ont.po_item AS i ON i.id = v.po_item_id
JOIN ont.process_event AS ev ON ev._src_system = p._src_system
                            AND ev._src_record_id = p._src_record_id
WHERE i.purchase_order_id = ANY(%(po)s)
"""


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("a text column held another type")
    return value


def _when(value: object) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("a timestamp column held another type")
    return value.astimezone(UTC)


def _count(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("an integer column held another type")
    return value


def _money(value: object) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("a numeric column held another type")
    return value


@dataclass(frozen=True)
class _ItemRow:
    item_id: str
    flow: str
    spend: str | None
    quantity: int | None
    net: Decimal


def _valued(item: _ItemRow) -> bool:
    """A positive value, or zero on a consignment line (valued only when consumed; ADR-17)."""
    return item.net > 0 or (item.net == 0 and item.flow == "CONSIGNMENT")


def _dominant_flow(items: Sequence[_ItemRow]) -> str:
    counts = Counter(item.flow for item in items)
    return min(counts, key=lambda flow: (-counts[flow], flow))


def population(
    conn: Conn, settings: RuleSettings, forced: frozenset[str] = frozenset()
) -> list[PoRow]:
    """The population of 3.17 (spec 5.2), in key order.

    A forced PO is read even when it belongs to another company: the two-way-match orders the
    planter needs exist only there (ADR-17). ERPNext books every sampled order in one company.
    """
    params = {"company": settings.company, "forced": sorted(forced)}
    items: dict[str, list[_ItemRow]] = {}
    numbers: dict[str, str] = {}
    for po_id, document_no, item_id, flow, spend, quantity, net in conn.execute(
        POPULATION_SQL, params
    ).fetchall():
        key = _text(po_id)
        numbers[key] = _text(document_no)
        items.setdefault(key, []).append(
            _ItemRow(
                item_id=_text(item_id),
                flow=_text(flow),
                spend=None if spend is None else _text(spend),
                quantity=_count(quantity),
                net=_money(net),
            )
        )
    created: dict[str, tuple[datetime, str]] = {}
    for po_id, occurred_at, ts_quality in conn.execute(CREATED_SQL, params).fetchall():
        created.setdefault(_text(po_id), (_when(occurred_at), _text(ts_quality)))

    rows: list[PoRow] = []
    for key in sorted(items):
        ordered = sorted(items[key], key=lambda item: item.item_id)
        if any(item.quantity is None or not _valued(item) for item in ordered):
            continue
        if key not in created:
            continue
        ts, ts_quality = created[key]
        if ts < FIRST_CREATED or not decide_po(ts, ts_quality, settings.cutover).include:
            continue
        rows.append(
            PoRow(
                key=key,
                document_no=numbers[key],
                flow=_dominant_flow(ordered),
                spend=ordered[0].spend or UNSPECIFIED,
                items=len(ordered),
                created_at=ts,
            )
        )
    return rows


def load_facts(conn: Conn, pos: Sequence[PoRow]) -> dict[str, PoFacts]:
    """The ont rows of the given POs, grouped by PO key (one statement per kind)."""
    keys = [po.key for po in pos]
    if not keys:
        return {}
    params = {"po": keys}
    items: dict[str, list[ItemFact]] = {}
    grs: dict[str, list[GrFact]] = {}
    invs: dict[str, list[InvFact]] = {}
    pays: dict[str, list[PayFact]] = {}
    for po_id, item_id, flow, quantity in conn.execute(ITEMS_SQL, params).fetchall():
        items.setdefault(_text(po_id), []).append(
            ItemFact(id=_text(item_id), flow=_text(flow), quantity=_count(quantity))
        )
    for po_id, key, item_id, event_id, posted, quantity, quality in conn.execute(
        GR_SQL, params
    ).fetchall():
        grs.setdefault(_text(po_id), []).append(
            GrFact(
                key=_text(key),
                item_id=_text(item_id),
                event_id=_text(event_id),
                posted_at=_when(posted),
                ts_quality=_text(quality),
                quantity=_count(quantity),
            )
        )
    for po_id, key, item_id, event_id, posted, status, amount, quality in conn.execute(
        INV_SQL, params
    ).fetchall():
        invs.setdefault(_text(po_id), []).append(
            InvFact(
                key=_text(key),
                item_id=_text(item_id),
                event_id=_text(event_id),
                posted_at=_when(posted),
                ts_quality=_text(quality),
                status=_text(status),
                amount=_money(amount),
            )
        )
    for po_id, invoice_key, key, event_id, cleared, amount, quality in conn.execute(
        PAY_SQL, params
    ).fetchall():
        pays.setdefault(_text(po_id), []).append(
            PayFact(
                key=_text(key),
                invoice_key=_text(invoice_key),
                event_id=_text(event_id),
                cleared_at=_when(cleared),
                ts_quality=_text(quality),
                amount=_money(amount),
            )
        )
    found = set(items) | set(grs) | set(invs) | set(pays)
    return {
        po_id: PoFacts(
            items=tuple(items.get(po_id, ())),
            grs=tuple(grs.get(po_id, ())),
            invs=tuple(invs.get(po_id, ())),
            pays=tuple(pays.get(po_id, ())),
        )
        for po_id in sorted(found)
    }


# -- command line ----------------------------------------------------------------------------------


def _run(size: int, seed: str, no_force: bool) -> int:
    settings = load_settings()
    forced = (
        frozenset() if no_force else read_forced(WORK_DIR / FORCED_NAME, WORK_DIR / FORCED_SHA_NAME)
    )
    now = datetime.now(UTC)
    # Each invocation needs its own journal receipt, even at the very same timestamp.
    # This nonce is not an input to selection, rendering or the reproducible sample hash.
    load_id = f"{new_load_id(STEP, now)}-{uuid4().hex}"
    conn = connect_loader()
    try:
        pop = population(conn, settings, forced)
        pos = select(pop, seed, size, forced)
        facts = load_facts(conn, pos)
        rendered = render(
            pos, len(pop), dict(Counter(row.stratum for row in pop)), facts, settings, seed
        )
        counts = write_outputs(WORK_DIR, rendered)
        runlog.start(conn, step=STEP, load_id=load_id, started_at=now, file_sha256=rendered.sha256)
        runlog.finish(
            conn,
            load_id=load_id,
            status="ok",
            counts={"sample": counts},
            finished_at=datetime.now(UTC),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(
        f"sample: {len(pos)} POs of {len(pop)} in the population, "
        f"{rendered.summary['items']} items -> {WORK_DIR / JSONL_NAME}"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ct_loader.sample", description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, default=DEFAULT_SIZE)
    parser.add_argument("--seed", default=default_seed())
    parser.add_argument("--no-force", action="store_true")
    args = parser.parse_args(argv)
    try:
        return _run(args.size, args.seed, args.no_force)
    except SampleError as error:
        print(f"sample: {error}")
        return error.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
