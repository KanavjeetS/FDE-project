"""The replay clock (Phase 4, task 4.3; PHASE_4_PLAN L18, §5.2).

One row, ops.clock, holds the as-of time the logic runs at. A run recomputes everything at that
time, so the clock can be frozen, advanced or set back.

    python -m ct_logic.clock show
    python -m ct_logic.clock set <as_of | cutover | end>
    python -m ct_logic.clock advance <step>      e.g. 7d or 12h
    python -m ct_logic.clock freeze
    python -m ct_logic.clock step <step>
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, cast

import psycopg

from ct_loader.settings import load as load_settings
from ct_logic.db import connect_logic
from ct_logic.types import END_OF_TIME

MODES: Final[tuple[str, ...]] = ("FROZEN", "STEPPING")
_ISO_UTC: Final = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")
_STEP: Final = re.compile(r"([1-9][0-9]*)([dh])")
_CLOCK_ROW: Final = (
    "SELECT as_of, mode, step_seconds, updated_run_id, updated_at FROM ops.clock WHERE id = 'main'"
)
_NO_ROW: Final = "ops.clock has no row; run `python -m ct_logic.clock set cutover` to create it"


@dataclass(frozen=True)
class ClockState:
    as_of: datetime
    mode: str  # FROZEN or STEPPING
    step_seconds: int
    updated_run_id: str | None
    updated_at: datetime


def parse_as_of(text: str, cutover: datetime) -> datetime:
    """An ISO time in UTC with a Z suffix, `cutover` (the settings cutover) or `end`."""
    if text == "end":
        return END_OF_TIME
    if text == "cutover":
        return cutover
    if not _ISO_UTC.fullmatch(text):
        raise ValueError("as_of must be an ISO time ending in Z, 'cutover' or 'end'")
    return datetime.fromisoformat(text).astimezone(UTC)


def parse_step(text: str) -> timedelta:
    """`7d` or `12h`: a positive whole number of days or hours."""
    match = _STEP.fullmatch(text)
    if match is None:
        raise ValueError("step must look like 7d or 12h")
    amount = int(match.group(1))
    if match.group(2) == "d":
        return timedelta(days=amount)
    return timedelta(hours=amount)


def get(conn: psycopg.Connection[tuple[object, ...]]) -> ClockState:
    row = conn.execute(_CLOCK_ROW).fetchone()
    if row is None:
        raise RuntimeError(_NO_ROW)
    as_of, mode, step_seconds, run_id, updated_at = row
    return ClockState(
        as_of=cast(datetime, as_of),
        mode=cast(str, mode),
        step_seconds=cast(int, step_seconds),
        updated_run_id=cast("str | None", run_id),
        updated_at=cast(datetime, updated_at),
    )


def set_(
    conn: psycopg.Connection[tuple[object, ...]],
    as_of: datetime,
    *,
    mode: str,
    run_id: str | None,
    step_seconds: int | None = None,
) -> ClockState:
    """Write the clock (creating the row if needed) and return it. The step is kept unless given."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of must carry a UTC offset")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if step_seconds is not None and step_seconds <= 0:
        raise ValueError("the step must be positive")
    conn.execute(
        "INSERT INTO ops.clock (id, as_of, mode, step_seconds, updated_run_id, updated_at) "
        "VALUES ('main', %s, %s, coalesce(%s, 604800), %s, now()) "
        "ON CONFLICT (id) DO UPDATE SET as_of = EXCLUDED.as_of, mode = EXCLUDED.mode, "
        "step_seconds = coalesce(%s, ops.clock.step_seconds), "
        "updated_run_id = EXCLUDED.updated_run_id, updated_at = EXCLUDED.updated_at",
        (as_of, mode, step_seconds, run_id, step_seconds),
    )
    return get(conn)


def advance(conn: psycopg.Connection[tuple[object, ...]], step: timedelta) -> ClockState:
    """Move as_of forward by `step`. Setting the clock back is `set`, not `advance`."""
    if step <= timedelta(0):
        raise ValueError("advance needs a positive step")
    cursor = conn.execute(
        "UPDATE ops.clock SET as_of = as_of + %s, updated_run_id = NULL, updated_at = now() "
        "WHERE id = 'main'",
        (step,),
    )
    if cursor.rowcount != 1:
        raise RuntimeError(_NO_ROW)
    return get(conn)


def _describe(state: ClockState) -> str:
    stamp = state.as_of.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"as_of={stamp} mode={state.mode} step_seconds={state.step_seconds}"


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="ct_logic.clock", description="The replay clock.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="print the clock")
    set_cmd = commands.add_parser("set", help="set as_of")
    set_cmd.add_argument("as_of", help="ISO time ending in Z, cutover or end")
    advance_cmd = commands.add_parser("advance", help="move as_of forward")
    advance_cmd.add_argument("step", help="7d or 12h")
    commands.add_parser("freeze", help="keep as_of and stop stepping")
    step_cmd = commands.add_parser("step", help="stepping mode with this step")
    step_cmd.add_argument("step", help="7d or 12h")
    args = parser.parse_args(list(argv))

    cutover = load_settings().cutover
    try:
        with connect_logic() as conn:
            current = get(conn)
            if args.command == "show":
                state = current
            elif args.command == "set":
                as_of = parse_as_of(args.as_of, cutover)
                state = set_(conn, as_of, mode=current.mode, run_id=None)
            elif args.command == "advance":
                state = advance(conn, parse_step(args.step))
            elif args.command == "freeze":
                state = set_(conn, current.as_of, mode="FROZEN", run_id=None)
            else:
                step = parse_step(args.step)
                state = set_(
                    conn,
                    current.as_of,
                    mode="STEPPING",
                    run_id=None,
                    step_seconds=int(step.total_seconds()),
                )
            conn.commit()
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(_describe(state))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
