"""Helpers of the rule-spec live tests (Phase 4, tasks 4.12-4.14; PHASE_4_PLAN sections 7.1 and 8).

The expected exceptions are parsed from logic/tests/fixtures/EXPECTED.md (the table of section 8.2),
so the live tests and the document cannot drift apart. A rule's spec SQL is streamed on the scratch
fixture, every row goes through the spec's to_candidate and the decision table (the Python twin and
the Zen tables must agree), and the winners are compared with the expected set exactly: no missing
fire and no extra fire. Nothing here writes to the database.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

import psycopg
import pytest

from ct_loader import settings as loader_settings
from ct_logic import config, features
from ct_logic.canon import cents
from ct_logic.engine import Engine, ZenEngine, load_manifest
from ct_logic.exceptions import select_winners
from ct_logic.paths import LOGIC_ROOT
from ct_logic.reference import ReferenceEngine
from ct_logic.types import END_OF_TIME, Fired, RuleId, RunContext

Conn = psycopg.Connection[tuple[object, ...]]
EXPECTED_PATH: Final = LOGIC_ROOT / "tests" / "fixtures" / "EXPECTED.md"
RUN_ID: Final = "logic-20261214T090000Z"

_FIRE: Final = re.compile(r"\b(R[1-8]|DQ1) (HIGH|MEDIUM|LOW)\b(.*)")
_REASON: Final = re.compile(r"^[A-Z][A-Z_]+$")
_VALUE: Final = re.compile(r"\b(\d[\d,]*\.\d{2})\b")
_ACTION: Final = re.compile(r"action (\w+)")
_CLOCK: Final = re.compile(r"(\d{4}-\d{2}-\d{2}|\d{2}-\d{2}): (.*)")
_PO: Final = re.compile(r"po\.[a-z]+\.[A-Za-z0-9_-]+")
_DASH: Final = "—"


@dataclass(frozen=True)
class Expect:
    """One expected fire of an item or purchase order (severity None: only the key matters)."""

    rule: str
    key: str
    severity: str | None
    reason: str | None
    value: Decimal | None
    action: str | None
    note: str  # the whole expected cell, for notes such as "(basis ENTITY)"


@dataclass(frozen=True)
class Expected:
    end: tuple[Expect, ...]
    # clock (23:59:59 UTC of the date) -> item key -> expected fires at that clock (() = none)
    at: Mapping[datetime, Mapping[str, tuple[Expect, ...]]]


@dataclass(frozen=True)
class Found:
    """A winning fire of the decision table, keyed by item (or purchase order for R5)."""

    key: str
    rule: str
    severity: str
    reason: str
    value: Decimal | None
    action: str | None
    target: str | None


def _rows(text: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith(("| ---", "| Item")):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 4:
            rows.append(cells)
    return rows


def _item_keys(first: str) -> list[str]:
    """Every item key of a row: 'sim SIM-R1 / SIM-R2' -> poi.sim.SIM-R1, poi.sim.SIM-R2."""
    src = "sim" if first.startswith("sim ") else "bpi"
    body = first[4:] if src == "sim" else first
    return [f"poi.{src}.{token.strip()}" for token in body.split("/")]


def _subject_keys(first: str, rule: str, text: str) -> list[str]:
    """The keys a fire applies to: all items for 'on both', the last item otherwise.

    R5 fires are on purchase orders: an explicit po. token in the cell, else po.bpi.<last token>.
    """
    items = _item_keys(first)
    if rule == "R5":
        explicit = _PO.search(text)
        return [explicit.group(0)] if explicit else [items[-1].replace("poi.", "po.", 1)]
    return items if "on both" in text else [items[-1]]


def _rule_of(text: str) -> str:
    match = _FIRE.search(text)
    return match.group(1) if match else ""


def _fires(cell: str, keys: list[str]) -> list[Expect]:
    """The fire of one cell, applied to each key. A cell carries at most one fire."""
    match = _FIRE.search(cell)
    if match is None:
        return []
    rule, severity, rest = match.group(1), match.group(2), match.group(3)
    reason = next((token for token in rest.split() if _REASON.match(token)), None)
    value = _VALUE.search(rest)
    action = _ACTION.search(cell)
    return [
        Expect(
            rule=rule,
            key=key,
            severity=severity,
            reason=reason,
            value=Decimal(value.group(1).replace(",", "")) if value else None,
            action=action.group(1) if action else None,
            note=cell,
        )
        for key in keys
    ]


def _clock_time(text: str) -> datetime:
    """'04-06' means 2018 (the fixture year); a full date is taken as written. End of day, UTC."""
    date = datetime.fromisoformat(text if len(text) == len("2018-04-04") else f"2018-{text}")
    return date.replace(hour=23, minute=59, second=59, tzinfo=UTC)


def parse_expected(text: str) -> Expected:
    """Parse the section 8.2 table of EXPECTED.md: the fires at the end and the dated checks."""
    end: list[Expect] = []
    at: dict[datetime, dict[str, tuple[Expect, ...]]] = {}
    for first, _setup, expected, other in _rows(text):
        rule = _rule_of(expected)
        if rule:
            end.extend(_fires(expected, _subject_keys(first, rule, expected)))
        items = _item_keys(first)
        for segment in other.split(";"):
            clock = _CLOCK.search(segment.strip())
            if clock is None:
                continue  # a note such as "then end: RESOLVED" or "back to 02-15: REOPENED"
            bucket = at.setdefault(_clock_time(clock.group(1)), {})
            content = clock.group(2).strip()
            if content.startswith(_DASH):
                for item in items:
                    bucket.setdefault(item, ())
                continue
            entries = _fires(content, [items[-1]])
            if entries:
                bucket[items[-1]] = tuple(entries)
    return Expected(
        end=tuple(end),
        at={when: dict(sorted(bucket.items())) for when, bucket in sorted(at.items())},
    )


def load_expected() -> Expected:
    return parse_expected(EXPECTED_PATH.read_text(encoding="utf-8"))


def live_ctx(as_of: datetime, *, resolve_entities: bool = True) -> RunContext:
    """The run context of the live runs: thresholds from settings.json, activities from config."""
    rules = loader_settings.load()
    _, activities = config.load()
    return RunContext(
        run_id=RUN_ID,
        as_of=as_of,
        reference_time=min(as_of, END_OF_TIME),
        tolerance_cents=cents(rules.tolerance_eur),
        dup_amount_rel=rules.dup_amount_rel,
        dup_window_days=rules.dup_window_days,
        dup_trigram_min=rules.dup_trigram_min,
        split_window_days=rules.split_window_days,
        resolve_entities=resolve_entities,
        activities=dict(activities),
    )


def _winners(engine: Engine, spec: Any, ctx: RunContext, conn: Conn) -> dict[str, Found]:
    rule: RuleId = spec.rule_id
    manifest = load_manifest()
    fired: list[Fired] = []
    for row in features.stream(conn, spec.sql_file, spec.params(ctx)):
        candidate = spec.to_candidate(row, ctx)
        decision = engine.decide(rule, candidate.inputs)
        if decision.fire:
            fired.append(Fired(candidate, decision, manifest[rule]))
    result: dict[str, Found] = {}
    for winner in select_winners(fired):
        cand = winner.candidate
        key = cand.po_id if cand.subject_type == "purchase_order" else cand.item_id
        assert key is not None, f"{rule} fire without an item or purchase order"
        assert key not in result, f"two {rule} fires on {key}"
        result[key] = Found(
            key=key,
            rule=rule,
            severity=winner.decision.severity,
            reason=winner.decision.reason,
            value=cand.value_at_risk_eur,
            action=cand.recommended_action,
            target=cand.recommended_target,
        )
    return result


def fires(conn: Conn, spec: Any, ctx: RunContext) -> dict[str, Found]:
    """The winners of one rule: decided by the Python twin, and the Zen tables must agree."""
    reference = _winners(ReferenceEngine(), spec, ctx, conn)
    zen = _winners(ZenEngine(), spec, ctx, conn)
    assert zen == reference, f"{spec.rule_id}: Zen tables and the Python twin disagree"
    return reference


def assert_matches(found: Mapping[str, Found], expected: Sequence[Expect], label: str) -> None:
    missing = sorted({e.key for e in expected} - set(found))
    extra = sorted(set(found) - {e.key for e in expected})
    assert not missing, f"{label}: expected fires missing on {missing}"
    assert not extra, f"{label}: unexpected fires on {extra}"
    for expect in expected:
        got = found[expect.key]
        where = f"{label} {expect.key}"
        assert expect.severity is None or got.severity == expect.severity, where
        assert expect.reason is None or got.reason == expect.reason, where
        assert expect.value is None or got.value == expect.value, f"{where}: {got.value}"
        assert expect.action is None or got.action == expect.action, where


def check_end(conn: Conn, spec: Any, expected: Expected, ctx: RunContext | None = None) -> None:
    """The fired set of the rule at the end of the data equals section 8.2 exactly."""
    rule_expected = [e for e in expected.end if e.rule == spec.rule_id]
    found = fires(conn, spec, ctx or live_ctx(END_OF_TIME))
    assert_matches(found, rule_expected, f"{spec.rule_id} at end")


def check_clocks(conn: Conn, spec: Any, expected: Expected) -> None:
    """At each dated clock of section 8.2 the listed items show the listed fires, and no others."""
    for when, by_key in expected.at.items():
        found = fires(conn, spec, live_ctx(when))
        for key, entries in by_key.items():
            mine = [e for e in entries if e.rule == spec.rule_id]
            label = f"{spec.rule_id} at {when.date()}"
            if mine:
                assert_matches({k: v for k, v in found.items() if k == key}, mine, label)
            else:
                assert key not in found, f"{label}: unexpected fire on {key}"


@pytest.fixture(scope="module")
def spec_build(scratch_db: str, settings: dict[str, str]) -> Iterator[None]:
    """Build feat.item_facts on the scratch copy once per module (the rule queries read it)."""
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=scratch_db,
        user=settings.get("PG_APP_USER", "ct_app"),
        password=settings["PG_APP_PASSWORD"],
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute("SET ROLE ct_logic")
        _, activities = config.load()
        features.ensure_item_facts(conn, dict(activities))
        yield None
    finally:
        conn.close()
