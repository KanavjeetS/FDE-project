"""Build the BPI ontology from stg (Phase 3, task 3.8; spec section 7.2).

One transaction per table, in TABLE_ORDER (foreign keys first). Each object table: a server-side
cursor streams SELECT_SQL in chunks of 50,000 rows; Python adds _ont_hash, _load_id and
_loaded_at to each chunk and COPYs it into a temp table; `upsert.merge` writes the rows whose hash
or links changed, and `upsert.stale` counts the BPI rows the source no longer has. A re-run
changes nothing.

CLI: `python -m ct_loader.build_ont.run [--tables a,b]` (writes one ops.load_run row, step
build_ont). Per-table counts are printed. payment_without_invoice (Clear Invoice events with no
live invoice in their case, so no payment row) is stored in the run's counts as a plain integer.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Final

import psycopg
from psycopg.types.json import Jsonb

from ct_loader import runlog
from ct_loader.build_ont.links import build_event_object
from ct_loader.build_ont.sql import CTX_SQL, SELECT_SQL
from ct_loader.build_ont.types import (
    COLUMNS,
    LINK_COLUMNS,
    TABLE_ORDER,
    TYPE_NAME,
    UnknownFlowTypeError,
    unknown_flow_types,
)
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts, format_counts
from ct_loader.upsert import (
    Cursor,
    copy_rows,
    ensure_org,
    hash_row,
    merge,
    stale,
    temp_like,
)

CHUNK: Final[int] = 50_000
BOOKKEEPING: Final[frozenset[str]] = frozenset({"_ont_hash", "_load_id", "_loaded_at"})
SCOPE_BPI: Final[str] = "_src_system = 'bpi'"


def _check_names(table: str, names: Sequence[str]) -> None:
    """The select list must be exactly the table's columns, less the three the builder adds."""
    if len(names) != len(set(names)):
        raise RuntimeError(f"{table}: a column is repeated in the select list")
    expected = {column for column in COLUMNS[table] if column not in BOOKKEEPING}
    missing = sorted(expected - set(names))
    extra = sorted(set(names) - expected)
    if missing or extra:
        raise RuntimeError(f"{table}: select list differs (missing {missing}, extra {extra})")


def _row(
    table: str,
    values: dict[str, object],
    load_id: str,
    loaded_at: datetime,
    columns: Sequence[str],
) -> tuple[object, ...]:
    """One output row: the selected values, the bookkeeping, and the hash of the selected values."""
    values["_load_id"] = load_id
    values["_loaded_at"] = loaded_at
    values["_ont_hash"] = hash_row(TYPE_NAME[table], values)
    return tuple(values[name] for name in columns)


def _check_flow_types(cur: Cursor) -> None:
    """Stop the build, listing every item category without a flow type (spec section 7.3)."""
    cur.execute("SELECT DISTINCT item_category FROM stg.bpi_case")
    unknown = unknown_flow_types(row[0] for row in cur.fetchall())  # type: ignore[misc]
    if unknown:
        raise UnknownFlowTypeError(f"item categories with no flow type: {', '.join(unknown)}")


def _start_context(cur: Cursor) -> None:
    for statement in CTX_SQL:
        cur.execute(statement)


def build_table(
    cur: Cursor, table: str, *, load_id: str, loaded_at: datetime, chunk: int = CHUNK
) -> TableCounts:
    """Write one object table from SELECT_SQL[table] (the caller holds the transaction)."""
    target = f"ont.{table}"
    columns = COLUMNS[table]
    temp = temp_like(cur, target)
    with cur.connection.cursor(name=f"build_ont_{table}") as stream:
        stream.itersize = chunk
        stream.execute(SELECT_SQL[table])
        names = [column.name for column in stream.description or []]
        _check_names(table, names)
        while True:
            batch = stream.fetchmany(chunk)
            if not batch:
                break
            rows = [
                _row(table, dict(zip(names, values, strict=True)), load_id, loaded_at, columns)
                for values in batch
            ]
            copy_rows(cur, temp, columns, rows)
    counts = merge(
        cur,
        target=target,
        temp=temp,
        columns=columns,
        key="id",
        compare=("_ont_hash", *LINK_COLUMNS[table]),
    )
    # The stale anti-join must be a hash or merge anti-join: a nested loop rescans the temp table
    # per row (measured: 9+ minutes at IO wait for po_item). ANALYZE gives the planner this
    # transaction's rows.
    cur.execute(f"ANALYZE {target}")
    cur.execute("SET LOCAL enable_nestloop = off")
    scope_stale = stale(cur, target=target, temp=temp, key="id", scope_sql=SCOPE_BPI)
    return replace(counts, stale=scope_stale)


def _build(cur: Cursor, table: str, *, load_id: str, loaded_at: datetime) -> TableCounts:
    if table == "organization":
        return ensure_org(cur, load_id=load_id, loaded_at=loaded_at)
    if table == "event_object":
        return build_event_object(cur, load_id=load_id, loaded_at=loaded_at)
    return build_table(cur, table, load_id=load_id, loaded_at=loaded_at)


def run(
    conn: psycopg.Connection[tuple[object, ...]],
    *,
    load_id: str,
    loaded_at: datetime,
    tables: Sequence[str] = TABLE_ORDER,
) -> dict[str, TableCounts]:
    """Build the tables in order, one transaction each. Keys are "ont.<table>"."""
    unknown_table = [name for name in tables if name not in TABLE_ORDER]
    if unknown_table:
        raise ValueError(f"unknown table: {', '.join(unknown_table)}")
    with conn.cursor() as cur:
        cur.execute("SET work_mem = '256MB'")
        _check_flow_types(cur)
        _start_context(cur)
    conn.commit()
    results: dict[str, TableCounts] = {}
    for table in tables:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL synchronous_commit = off")
            results[f"ont.{table}"] = _build(cur, table, load_id=load_id, loaded_at=loaded_at)
        conn.commit()
    return results


def payment_without_invoice(cur: Cursor) -> int:
    """Clear Invoice events with no live invoice in their case: they get no payment row."""
    cur.execute("SELECT count(*) FROM ctx_payment WHERE invoice_event_id IS NULL")
    row = cur.fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("the payment count returned no row")
    return row[0]


def _store_extra(
    conn: psycopg.Connection[tuple[object, ...]], load_id: str, extra: Mapping[str, int]
) -> None:
    conn.execute(
        "UPDATE ops.load_run SET counts = counts || %s WHERE load_id = %s",
        (Jsonb(dict(extra)), load_id),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the BPI ontology from stg (Phase 3, task 3.8)."
    )
    parser.add_argument(
        "--tables",
        default=",".join(TABLE_ORDER),
        help="comma-separated subset of the tables, in build order (default: all)",
    )
    args = parser.parse_args(argv)
    tables = tuple(name for name in str(args.tables).split(",") if name)
    now = datetime.now(UTC)
    load_id = new_load_id("build_ont", now)
    conn = connect_loader()
    try:
        runlog.start(conn, step="build_ont", load_id=load_id, started_at=now, source_system="bpi")
        conn.commit()
        try:
            counts = run(conn, load_id=load_id, loaded_at=now, tables=tables)
            with conn.cursor() as cur:
                without_invoice = payment_without_invoice(cur)
            runlog.finish(
                conn, load_id=load_id, status="ok", counts=counts, finished_at=datetime.now(UTC)
            )
            _store_extra(conn, load_id, {"ont.payment_without_invoice": without_invoice})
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
    sys.stdout.write(format_counts(counts) + "\n")
    sys.stdout.write(f"payment_without_invoice={without_invoice}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
