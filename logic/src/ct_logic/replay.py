"""Replay the logic over a span of clock times (Phase 4, task 4.18; PHASE_4_PLAN sections 5.2, 7.1).

    python -m ct_logic.replay --from 2018-02-15T00:00:00Z --to 2018-04-06T00:00:00Z --step 30d
    python -m ct_logic.replay --from 2018-02-15T00:00:00Z --to end --step 30d --export auto

Each tick is one logic run at the tick's time, and the clock is set to that time (run() with
set_clock). The ticks start at --from and step by --step up to --to, and --to itself is the last
tick. With --to end the steps stop at the data end (feat.build.data_end) and a final tick at `end`
closes the replay. --export auto writes each tick's export under data/work/logic/.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

from ct_loader import settings as loader_settings
from ct_logic import config, features
from ct_logic.clock import parse_as_of, parse_step
from ct_logic.db import connect_logic
from ct_logic.engine import make_engine
from ct_logic.run import LockHeld, UsageError, export_destination, run, utc_now
from ct_logic.types import END_OF_TIME

_STAMP: Final = "%Y-%m-%dT%H:%M:%SZ"


def schedule(start: datetime, stop: datetime, step: timedelta) -> list[datetime]:
    """start, start + step, ... while before stop, then stop itself (never repeated)."""
    if step <= timedelta(0):
        raise UsageError("the step must be positive")
    if stop < start:
        raise UsageError("the stop time is before the start")
    ticks: list[datetime] = []
    current = start
    while current < stop:
        ticks.append(current)
        current += step
    ticks.append(stop)
    return ticks


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="ct_logic.replay", description="Replay the logic over time."
    )
    parser.add_argument(
        "--from", dest="start", required=True, help="first tick: ISO time ending in Z"
    )
    parser.add_argument("--to", required=True, help="last tick: ISO time ending in Z, or end")
    parser.add_argument("--step", required=True, help="7d or 12h")
    parser.add_argument("--engine", choices=("zen", "reference"), default="zen")
    parser.add_argument(
        "--export", default=None, help="auto: one export per tick under data/work/logic"
    )
    args = parser.parse_args(list(argv))
    to_end = args.to == "end"
    try:
        cutover = loader_settings.load().cutover
        start = parse_as_of(args.start, cutover)
        step = parse_step(args.step)
        stop = END_OF_TIME if to_end else parse_as_of(args.to, cutover)  # unused when to_end
        if start == END_OF_TIME:
            raise UsageError("--from must be a real time, not end")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        _, activities = config.load()
        with connect_logic() as conn:
            if to_end:
                _, data_end = features.ensure_item_facts(conn, activities)
                conn.commit()
                ticks = [*schedule(start, data_end, step), END_OF_TIME]
            else:
                ticks = schedule(start, stop, step)
            engine = make_engine(args.engine)
            for when in ticks:
                result = run(
                    conn,
                    as_of=when,
                    engine=engine,
                    export_path=export_destination(args.export, when),
                    now=utc_now,
                    set_clock=True,
                )
                print(
                    f"{when:{_STAMP}} run_id={result.run_id} "
                    f"export_sha256={result.export_sha256 or '-'}"
                )
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except LockHeld as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
