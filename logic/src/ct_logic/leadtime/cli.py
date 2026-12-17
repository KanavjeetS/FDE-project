"""Command line of the lead-time model (Phase 4, task 4.15; make target `leadtime`).

    python -m ct_logic.leadtime.cli [--out data/work/models]

Builds the item facts if their inputs changed, loads the population of leadtime_dataset.sql, trains
the P50 and P90 models, writes data/work/models/leadtime-<version>/ and leadtime-report.json, and,
only when the model shipped, replaces feat.lead_time_pred with the predictions of the open items at
the clock. The run holds the logic advisory lock. Exit codes: 0 ok, 1 failure, 2 usage, 4 another
logic run holds the lock.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import psycopg

from ct_logic import clock, config, db, features
from ct_logic.config import LeadtimeConfig
from ct_logic.leadtime import dataset, model
from ct_logic.leadtime.dataset import Item
from ct_logic.paths import LOGIC_ROOT

Conn = psycopg.Connection[Any]

REPO_ROOT: Final = LOGIC_ROOT.parent
DEFAULT_OUT: Final = REPO_ROOT / "data" / "work" / "models"
EXIT_OK: Final = 0
EXIT_FAILURE: Final = 1
EXIT_LOCKED: Final = 4
_LOCK_SQL: Final = "SELECT pg_try_advisory_lock(hashtext('ct_logic'))"
_UNLOCK_SQL: Final = "SELECT pg_advisory_unlock(hashtext('ct_logic'))"
_RUN_TAKEN_SQL: Final = "SELECT 1 FROM ops.logic_run WHERE run_id = %s"


def load_items(conn: Conn, activities: Mapping[str, Sequence[str]]) -> list[Item]:
    """The whole population of leadtime_dataset.sql as items (the history needs all of them)."""
    rows = features.stream(conn, "leadtime_dataset.sql", dataset.params(activities))
    return [dataset.item_from_row(row) for row in rows]


def run(
    conn: Conn,
    *,
    leadtime: LeadtimeConfig,
    activities: Mapping[str, Sequence[str]],
    data_end: datetime,
    as_of: datetime,
    run_id: str,
    out_root: Path,
) -> tuple[model.Report, int]:
    """One training run and, when the model shipped, its predictions. Commits; returns (report,
    predictions written)."""
    items = load_items(conn, activities)
    built = dataset.build(items, data_end)
    trained = model.train(built.rows, leadtime)
    model.write_outputs(trained, out_root)
    predicted = model.predictions(trained, items, as_of)
    written = model.write_predictions(
        conn,
        predicted,
        shipped=trained.report.shipped,
        run_id=run_id,
        as_of=as_of,
        model_version=leadtime.version,
    )
    conn.commit()
    return trained.report, written


def _run_taken(conn: Conn, run_id: str) -> bool:
    return conn.execute(_RUN_TAKEN_SQL, (run_id,)).fetchone() is not None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="leadtime", description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg, roles = config.load()
        conn = db.connect_logic()
    except Exception as exc:
        print(f"leadtime: {type(exc).__name__}: {exc}")
        return EXIT_FAILURE
    try:
        locked = conn.execute(_LOCK_SQL).fetchone()
        if locked is None or not locked[0]:
            print("leadtime: another logic run holds the lock")
            return EXIT_LOCKED
        try:
            _, data_end = features.ensure_item_facts(conn, roles)
            as_of = clock.get(conn).as_of
            run_id = db.new_run_id(datetime.now(UTC), lambda rid: _run_taken(conn, rid))
            report, written = run(
                conn,
                leadtime=cfg.leadtime,
                activities=roles,
                data_end=data_end,
                as_of=as_of,
                run_id=run_id,
                out_root=args.out,
            )
        except Exception as exc:
            conn.rollback()
            print(f"leadtime: {type(exc).__name__}: {exc}")
            return EXIT_FAILURE
        finally:
            conn.execute(_UNLOCK_SQL)
            conn.commit()
    finally:
        conn.close()
    metrics: Mapping[str, str] = report.metrics
    print(
        f"leadtime {report.version}: shipped={str(report.shipped).lower()} "
        f"pinball50={metrics['pinball50']} base={metrics['base_pinball50']} "
        f"pinball90={metrics['pinball90']} base={metrics['base_pinball90']} "
        f"predictions={written}"
    )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
