"""XES <-> OCEL cross-check of the staged BPI 2019 logs (Phase 3, task 3.6; gate G3.2).

Compares stg.bpi_event (XES, task 3.4) with stg.ocel_event (OCEL, task 3.6):
  - the total number of events;
  - the number of events per activity;
  - every OCEL item object (POItem) maps to exactly one XES case, through the cID attribute of the
    events that reference it, and every XES case has one item object.
Every difference is listed with both sides. Nothing is changed in stg: the check only reads, and it
writes a JSON report under data/work/ plus one ops.load_run row (step 'crosscheck').
"""

from __future__ import annotations

import argparse
import json
import resource
import sys
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_dataplane.db import REPO_ROOT
from ct_loader import runlog
from ct_loader.db import connect_loader, new_load_id

Conn = psycopg.Connection[tuple[object, ...]]
REPORT_PATH: Final[Path] = REPO_ROOT / "data" / "work" / "crosscheck_bpi.json"


@dataclass(frozen=True)
class Difference:
    """One disagreement. xes and ocel are the two counts (None where a count does not apply)."""

    kind: str
    subject: str
    xes: int | None = None
    ocel: int | None = None


def activity_differences(xes: Mapping[str, int], ocel: Mapping[str, int]) -> list[Difference]:
    """Activities whose event counts differ; an activity missing on one side counts as 0."""
    names = sorted(set(xes) | set(ocel))
    return [
        Difference("activity_count", name, xes.get(name, 0), ocel.get(name, 0))
        for name in names
        if xes.get(name, 0) != ocel.get(name, 0)
    ]


def event_total_difference(xes_total: int, ocel_total: int) -> list[Difference]:
    if xes_total == ocel_total:
        return []
    return [Difference("event_count", "all", xes_total, ocel_total)]


def item_differences(
    item_cases: Mapping[str, frozenset[str | None]], case_ids: AbstractSet[str]
) -> list[Difference]:
    """Compare the case ids seen on each item object's events with the XES case ids.

    item_cases maps an OCEL item object id to the distinct cID values of its events (None when an
    event has no cID). A case id of XES that no item object carries is reported as well.
    """
    found: list[Difference] = []
    matched: set[str] = set()
    for item in sorted(item_cases):
        values = item_cases[item]
        if len(values) > 1:
            found.append(Difference("item_multiple_cases", item, None, len(values)))
            matched.update(value for value in values if value is not None)
            continue
        (only,) = values
        if only is None:
            found.append(Difference("item_without_case_id", item))
        elif only not in case_ids:
            found.append(Difference("item_without_xes_case", item))
        else:
            matched.add(only)
    for case_id in sorted(set(case_ids) - matched):
        found.append(Difference("xes_case_without_item", case_id))
    return found


# ─── reading the staged tables ────────────────────────────────────────────────────────────────

_XES_ACTIVITIES: Final[str] = "SELECT activity, count(*) FROM stg.bpi_event GROUP BY activity"
_OCEL_ACTIVITIES: Final[str] = "SELECT event_type, count(*) FROM stg.ocel_event GROUP BY event_type"
_ITEM_CASES: Final[str] = (
    "SELECT o.object_id, array_agg(DISTINCT ev.attrs->>'cID') "
    "FROM stg.ocel_object AS o "
    "LEFT JOIN stg.ocel_e2o AS e ON e.object_id = o.object_id "
    "LEFT JOIN stg.ocel_event AS ev ON ev.event_id = e.event_id "
    "WHERE o.object_type = 'POItem' GROUP BY o.object_id"
)
_MISSING_OBJECTS: Final[str] = (
    "SELECT e.object_id, count(*) FROM stg.ocel_e2o AS e "
    "LEFT JOIN stg.ocel_object AS o ON o.object_id = e.object_id "
    "WHERE o.object_id IS NULL GROUP BY e.object_id ORDER BY e.object_id"
)


def _rows(conn: Conn, sql: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute(sql).fetchall()]


def run_checks(conn: Conn) -> dict[str, object]:
    """Run every comparison against the staged tables and return the report as plain data."""
    xes_activities = {str(name): int(count) for name, count in _rows(conn, _XES_ACTIVITIES)}
    ocel_activities = {str(name): int(count) for name, count in _rows(conn, _OCEL_ACTIVITIES)}
    xes_total = sum(xes_activities.values())
    ocel_total = sum(ocel_activities.values())
    case_ids = {str(row[0]) for row in _rows(conn, "SELECT case_id FROM stg.bpi_case")}
    item_cases: dict[str, frozenset[str | None]] = {
        str(object_id): frozenset(None if value is None else str(value) for value in values)
        for object_id, values in _rows(conn, _ITEM_CASES)
    }
    missing = [
        Difference("object_not_listed", str(object_id), None, int(refs))
        for object_id, refs in _rows(conn, _MISSING_OBJECTS)
    ]
    differences = [
        *event_total_difference(xes_total, ocel_total),
        *activity_differences(xes_activities, ocel_activities),
        *item_differences(item_cases, case_ids),
        *missing,
    ]
    return {
        "xes_events": xes_total,
        "ocel_events": ocel_total,
        "xes_cases": len(case_ids),
        "ocel_item_objects": len(item_cases),
        "differences": [asdict(d) for d in differences],
        "unexplained": len(differences),
    }


# ─── CLI ──────────────────────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XES <-> OCEL cross-check (Phase 3, task 3.6).")
    parser.add_argument("--report", type=Path, default=REPORT_PATH)
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    load_id = new_load_id("crosscheck", now)
    conn = connect_loader()
    try:
        runlog.start(
            conn, step="crosscheck", load_id=load_id, started_at=now, source_system="bpi2019"
        )
        conn.commit()
        try:
            report = run_checks(conn)
            report["checked_at"] = now.isoformat()
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
            runlog.finish(
                conn, load_id=load_id, status="ok", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            runlog.finish(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
    finally:
        conn.close()
    print(
        f"xes_events={report['xes_events']} ocel_events={report['ocel_events']} "
        f"xes_cases={report['xes_cases']} ocel_item_objects={report['ocel_item_objects']} "
        f"differences={report['unexplained']}"
    )
    print(f"report {args.report}")
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"peak RSS {peak_mib:.0f} MiB", file=sys.stderr)
    return 0 if report["unexplained"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
