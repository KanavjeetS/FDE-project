"""DQ flags on the typed event tables (Phase 3, task 3.7; ADR-13 item 6; DESIGN section 4).

The flags only: ts_quality and tie_group are set, and no source column changes (CLAUDE.md "keep the
dirt"). One value per event, by precedence PRE_2018 > FUTURE > TIED > OK. tie_group is set whenever
the event shares its timestamp with another event of the same group, whatever its ts_quality.

- bpi_event: the group is the case (same case_id and occurred_at).
- sim_event: the group is the object (same object and occurred_at, through stg.sim_e2o); an event
  tied on several objects takes the smallest object_id || '@' || timestamp.

Rerunning changes nothing: the UPDATE only touches rows whose flags differ.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Final, Literal

import psycopg

from ct_loader import runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts

Conn = psycopg.Connection[tuple[object, ...]]
TableName = Literal["bpi_event", "sim_event"]

BPI_FUTURE_AFTER: Final[datetime] = datetime(2020, 1, 1, tzinfo=UTC)
QUALITIES: Final[tuple[str, ...]] = ("OK", "PRE_2018", "FUTURE", "TIED")
_TS = "to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"

_BPI_TEMPLATE: Final[str] = """
WITH s AS (
    SELECT event_id, case_id, occurred_at,
           count(*) OVER (PARTITION BY case_id, occurred_at) AS n
    FROM stg.bpi_event
), c AS (
    SELECT event_id,
           CASE WHEN occurred_at < timestamptz '2018-01-01 00:00:00+00' THEN 'PRE_2018'
                WHEN occurred_at >= %(future_after)s THEN 'FUTURE'
                WHEN n > 1 THEN 'TIED' ELSE 'OK' END AS q,
           CASE WHEN n > 1 THEN case_id || '@' || @TS@ END AS g
    FROM s
)
UPDATE stg.bpi_event AS e SET ts_quality = c.q, tie_group = c.g
FROM c
WHERE e.event_id = c.event_id AND (e.ts_quality, e.tie_group) IS DISTINCT FROM (c.q, c.g);
"""

_SIM_TEMPLATE: Final[str] = """
WITH m AS (
    SELECT x.event_id, x.object_id, e.occurred_at,
           count(*) OVER (PARTITION BY x.object_id, e.occurred_at) AS n
    FROM stg.sim_e2o AS x
    JOIN stg.sim_event AS e ON e.event_id = x.event_id
), s AS (
    SELECT event_id, occurred_at,
           min(CASE WHEN n > 1 THEN object_id || '@' || @TS@ END) AS g
    FROM m
    GROUP BY event_id, occurred_at
), c AS (
    SELECT event_id,
           CASE WHEN occurred_at < timestamptz '2018-01-01 00:00:00+00' THEN 'PRE_2018'
                WHEN occurred_at >= %(future_after)s THEN 'FUTURE'
                WHEN g IS NOT NULL THEN 'TIED' ELSE 'OK' END AS q,
           g
    FROM s
)
UPDATE stg.sim_event AS e SET ts_quality = c.q, tie_group = c.g
FROM c
WHERE e.event_id = c.event_id AND (e.ts_quality, e.tie_group) IS DISTINCT FROM (c.q, c.g);
"""

_BPI_FLAG_SQL: Final[str] = _BPI_TEMPLATE.replace("@TS@", _TS)
_SIM_FLAG_SQL: Final[str] = _SIM_TEMPLATE.replace("@TS@", _TS)
_FLAG_SQL: Final[dict[str, str]] = {"bpi_event": _BPI_FLAG_SQL, "sim_event": _SIM_FLAG_SQL}
_COUNT_SQL: Final[dict[str, str]] = {
    "bpi_event": "SELECT count(*) FROM stg.bpi_event",
    "sim_event": "SELECT count(*) FROM stg.sim_event",
}
_SUMMARY_SQL: Final[dict[str, str]] = {
    "bpi_event": "SELECT ts_quality, count(*) FROM stg.bpi_event GROUP BY ts_quality",
    "sim_event": "SELECT ts_quality, count(*) FROM stg.sim_event GROUP BY ts_quality",
}
_TIES_SQL: Final[dict[str, str]] = {
    "bpi_event": "SELECT count(DISTINCT tie_group) FROM stg.bpi_event",
    "sim_event": "SELECT count(DISTINCT tie_group) FROM stg.sim_event",
}


def load_day(now: datetime) -> datetime:
    """The load day at 00:00 UTC: the FUTURE cut-off of the simulated log (ADR-13 item 6)."""
    moment = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return datetime(moment.year, moment.month, moment.day, tzinfo=UTC)


def flag_sql(table: TableName) -> str:
    """The one UPDATE that sets ts_quality and tie_group. `future_after` is a named parameter."""
    try:
        return _FLAG_SQL[table]
    except KeyError:
        raise ValueError(f"no DQ flags for table {table!r}") from None


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"expected an integer from the database, got {type(value).__name__}")
    return value


def _one_int(conn: Conn, sql: str) -> int:
    with conn.cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
    if row is None:
        raise RuntimeError(f"the statement returned no row: {sql}")
    return _int(row[0])


def apply(conn: Conn, *, table: TableName, future_after: datetime) -> TableCounts:
    """Set the flags. updated = rows whose flags changed; unchanged = the other rows."""
    with conn.cursor() as cursor:
        cursor.execute(flag_sql(table), {"future_after": future_after})
        updated = cursor.rowcount
    total = _one_int(conn, _COUNT_SQL[table])
    return TableCounts(inserted=0, updated=updated, unchanged=total - updated)


def summary(conn: Conn, table: TableName) -> dict[str, int]:
    """How many events carry each ts_quality, and how many tie groups there are."""
    result = dict.fromkeys(QUALITIES, 0)
    with conn.cursor() as cursor:
        cursor.execute(_SUMMARY_SQL[table])
        rows = cursor.fetchall()
    for quality, count in rows:
        result[str(quality)] = _int(count)
    result["tie_groups"] = _one_int(conn, _TIES_SQL[table])
    return result


def _utc(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set the DQ flags on a typed event table.")
    parser.add_argument("--table", choices=("bpi_event", "sim_event"), required=True)
    parser.add_argument(
        "--future-after",
        type=_utc,
        default=None,
        help="ISO 8601 cut-off for FUTURE (default: 2020-01-01 for bpi, the load day for sim)",
    )
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    table: TableName = args.table
    future_after: datetime = args.future_after or (
        BPI_FUTURE_AFTER if table == "bpi_event" else load_day(now)
    )
    load_id = new_load_id("dq_bpi", now)
    conn = connect_loader()
    try:
        runlog.start(conn, step="dq_bpi", load_id=load_id, started_at=now)
        conn.commit()
        try:
            counts = {f"stg.{table}": apply(conn, table=table, future_after=future_after)}
            conn.commit()
        except Exception:
            conn.rollback()
            runlog.finish(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
        runlog.finish(
            conn, load_id=load_id, status="ok", counts=counts, finished_at=datetime.now(UTC)
        )
        conn.commit()
        flags = summary(conn, table)
        conn.commit()
    finally:
        conn.close()
    print(runlog.format_counts(counts))
    print(f"{table} " + " ".join(f"{key}={value}" for key, value in flags.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
