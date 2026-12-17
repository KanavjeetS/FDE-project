"""The logic report: volume, inbox and conformance at a clock (PHASE_4_PLAN section 9.1 G4.10).

    python -m ct_logic.report [--as-of clock|end|ISO] [--out PATH]

It writes data/work/logic/report-<as_of>.json (end for the end of data). summarise() is pure.
The report counts the exceptions that are active (OPEN, ASSIGNED or SNOOZED) as the last run left
them: per 1,000 items of each rule and source, the inbox size per analyst (above the target, the ADR
records it; L32, the rules are not tuned to meet it), the declare violations, and the share of the
active exceptions that rely on synthetic facts.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_loader import settings as loader_settings
from ct_logic import clock, config, declare
from ct_logic.clock import parse_as_of
from ct_logic.db import connect_logic
from ct_logic.run import WORK_DIR
from ct_logic.types import END_OF_TIME, RULE_IDS

Conn = psycopg.Connection[Any]
_ITEMS_SQL: Final = (
    "SELECT src_system, count(*) FROM feat.item_facts GROUP BY src_system ORDER BY src_system"
)
_FIRES_SQL: Final = (
    "SELECT d.rule_id, coalesce((SELECT i.src_system FROM feat.item_facts AS i "
    "WHERE i.item_id = d.item_id), (SELECT min(i.src_system) FROM feat.item_facts AS i "
    "WHERE i.po_id = d.po_id), 'none') AS source, count(*) "
    "FROM ops.exception_detail AS d JOIN ont.exception AS e ON e.id = d.exception_id "
    "WHERE e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED') GROUP BY 1, 2 ORDER BY 1, 2"
)
_ACTIVE_SQL: Final = (
    "SELECT count(*), count(*) FILTER (WHERE d.relies_on_synthetic) "
    "FROM ont.exception AS e JOIN ops.exception_detail AS d ON d.exception_id = e.id "
    "WHERE e.status IN ('OPEN', 'ASSIGNED', 'SNOOZED')"
)
_INBOX_SQL: Final = "SELECT count(*) FROM ops.inbox_po"
_CONFORMANCE_SQL: Final = (
    "SELECT check_id, count(*) FROM feat.conformance_violation GROUP BY check_id ORDER BY check_id"
)
_TWO_PLACES: Final = Decimal("0.01")
_FOUR_PLACES: Final = Decimal("0.0001")


@dataclass(frozen=True)
class ReportInputs:
    """The counts the report is made of, as the SQL returns them."""

    as_of_label: str
    items: Mapping[str, int]  # item facts per source system
    fires: Mapping[tuple[str, str], int]  # (rule, source) -> active exceptions
    po_groups: int  # purchase orders with an active exception (ops.inbox_po)
    conformance: Mapping[str, int]  # declare check -> violations
    open_exceptions: int
    synthetic_exceptions: int


def as_of_label(as_of: datetime) -> str:
    """`end` for the end of the data, else the compact UTC stamp used in file names."""
    if as_of == END_OF_TIME:
        return "end"
    return f"{as_of.astimezone(UTC):%Y%m%dT%H%M%SZ}"


def _fixed(value: Decimal, places: Decimal) -> str:
    return str(value.quantize(places, rounding=ROUND_HALF_UP))


def summarise(
    inputs: ReportInputs, *, analysts: int, inbox_target_per_analyst: int
) -> dict[str, object]:
    """The report as a JSON-ready mapping. Rates and shares are strings with fixed places."""
    if analysts <= 0:
        raise ValueError("analysts must be positive")
    sources = sorted({*inputs.items, *(source for _, source in inputs.fires)})
    rates: dict[str, dict[str, str | None]] = {}
    for rule in RULE_IDS:
        rates[rule] = {}
        for source in sources:
            items = inputs.items.get(source, 0)
            fires = inputs.fires.get((rule, source), 0)
            rates[rule][source] = (
                None if items == 0 else _fixed(Decimal(fires) * 1000 / Decimal(items), _TWO_PLACES)
            )
    per_analyst = Decimal(inputs.po_groups) / Decimal(analysts)
    synthetic_share = (
        None
        if inputs.open_exceptions == 0
        else _fixed(
            Decimal(inputs.synthetic_exceptions) / Decimal(inputs.open_exceptions), _FOUR_PLACES
        )
    )
    return {
        "as_of": inputs.as_of_label,
        "items": {source: inputs.items[source] for source in sorted(inputs.items)},
        "fires_per_1000_items": rates,
        "exceptions_open": inputs.open_exceptions,
        "open_po_groups": inputs.po_groups,
        "analysts": analysts,
        "open_po_groups_per_analyst": _fixed(per_analyst, _TWO_PLACES),
        "inbox_target_per_analyst": inbox_target_per_analyst,
        "over_inbox_target": per_analyst > inbox_target_per_analyst,
        "conformance_violations": {
            check: int(inputs.conformance.get(check, 0)) for check in declare.CHECK_IDS
        },
        "relies_on_synthetic_share": synthetic_share,
    }


def collect(conn: Conn, label: str) -> ReportInputs:
    """The report counts from the current state of the logic tables (read only)."""
    items = {str(src): int(count) for src, count in conn.execute(_ITEMS_SQL).fetchall()}
    fires = {
        (str(rule), str(source)): int(count)
        for rule, source, count in conn.execute(_FIRES_SQL).fetchall()
    }
    open_count, synthetic = conn.execute(_ACTIVE_SQL).fetchone() or (0, 0)
    groups = conn.execute(_INBOX_SQL).fetchone()
    conformance = {
        str(check): int(count) for check, count in conn.execute(_CONFORMANCE_SQL).fetchall()
    }
    return ReportInputs(
        as_of_label=label,
        items=items,
        fires=fires,
        po_groups=int(groups[0]) if groups else 0,
        conformance=conformance,
        open_exceptions=int(open_count),
        synthetic_exceptions=int(synthetic),
    )


def _clock_as_of(conn: Conn) -> datetime:
    return clock.get(conn).as_of


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="ct_logic.report", description="The logic report.")
    parser.add_argument("--as-of", default="clock", help="clock (default), end, or an ISO time")
    parser.add_argument(
        "--out", type=Path, default=None, help="default data/work/logic/report-<as_of>.json"
    )
    args = parser.parse_args(list(argv))
    try:
        cfg, _ = config.load()
        cutover = loader_settings.load().cutover
        explicit = None if args.as_of == "clock" else parse_as_of(args.as_of, cutover)
        with connect_logic() as conn:
            as_of = _clock_as_of(conn) if explicit is None else explicit
            inputs = collect(conn, as_of_label(as_of))
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    payload = summarise(
        inputs,
        analysts=cfg.analysts,
        inbox_target_per_analyst=cfg.inbox_target_per_analyst,
    )
    label = as_of_label(as_of)
    out = args.out if args.out is not None else WORK_DIR / f"report-{label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"report: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
