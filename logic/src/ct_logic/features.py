"""Item facts and their input fingerprint (Phase 4, task 4.8; PHASE_4_PLAN sections 3.1, 5.2, 6.1).

ensure_item_facts rebuilds feat.item_facts only when the fingerprint of the ontology inputs changed
(or when forced). The rebuild is one transaction: TRUNCATE, INSERT ... SELECT from item_facts.sql,
and the feat.build row. The item facts are clock-independent; the replay clock reads only through
the run's reference time.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast

import psycopg
from psycopg.rows import dict_row

from ct_logic.canon import canonical, sha256_text
from ct_logic.paths import read_sql

Conn = psycopg.Connection[Any]

ITEM_ROLES: Final[tuple[str, ...]] = (
    "po_create",
    "approval",
    "price_change",
    "vendor_invoice",
    "invoice",
    "clear",
)
ITEM_FACT_COLUMNS: Final[tuple[str, ...]] = (
    "item_id",
    "po_id",
    "supplier_id",
    "src_system",
    "flow_type",
    "item_type",
    "spend_area",
    "net_value_eur",
    "quantity",
    "promised_date",
    "c_at",
    "c_event",
    "po_c_at",
    "approval_first_at",
    "gr_first_at",
    "inv_first_at",
    "clear_first_at",
    "clear_first_ref",
    "r4_ev_at",
    "r4_ev_ref",
    "r4_ev_tsq",
    "pre2018_first_at",
    "future_first_at",
    "tied_first_at",
    "pr_id",
    "pr_created_at",
    "pr_status",
    "n_price_change",
)
BUILD_NAME: Final = "item_facts"
_cursor_ids = itertools.count(1)


def activity_params(
    activities: Mapping[str, Sequence[str]],
    roles: Sequence[str] = ITEM_ROLES,
) -> dict[str, list[str]]:
    """The act_<role> parameters of item_facts.sql. A role with no names is an error."""
    params: dict[str, list[str]] = {}
    for role in roles:
        names = activities.get(role)
        if not names:
            raise ValueError(f"no activity names for role {role!r}")
        params[f"act_{role}"] = list(names)
    return params


def fingerprint_from_rows(rows: Iterable[tuple[str, int, int]]) -> str:
    """SHA-256 of the canonical mapping table -> [row count, hash sum] (fingerprint.sql rows)."""
    table: dict[str, list[int]] = {}
    for name, count, total in rows:
        if name in table:
            raise ValueError(f"fingerprint table listed twice: {name}")
        table[name] = [int(count), int(total)]
    return sha256_text(canonical(table))


def fingerprint(conn: Conn) -> str:
    rows = conn.execute(read_sql("fingerprint.sql")).fetchall()
    return fingerprint_from_rows((str(row[0]), int(row[1]), int(row[2])) for row in rows)


def ensure_item_facts(
    conn: Conn,
    activities: Mapping[str, Sequence[str]],
    *,
    force: bool = False,
) -> tuple[bool, datetime]:
    """Rebuild feat.item_facts if its inputs changed (or when forced). Returns (rebuilt, data_end).

    data_end is the latest OK event time of the ontology (feat.build.data_end). The rebuild commits
    on success and rolls back on failure.
    """
    fp = fingerprint(conn)
    build = conn.execute(
        "SELECT data_fingerprint, data_end FROM feat.build WHERE name = %s", (BUILD_NAME,)
    ).fetchone()
    if build is not None and not force and build[0] == fp:
        return False, cast(datetime, build[1])
    try:
        conn.execute("TRUNCATE feat.item_facts")
        columns = ", ".join(ITEM_FACT_COLUMNS)
        # Only code constants and the feature file are formatted in; the values are parameters.
        insert = (
            f"INSERT INTO feat.item_facts ({columns}) "  # noqa: S608
            f"SELECT {columns} FROM ({read_sql('item_facts.sql')}) AS f"
        )
        conn.execute(insert, activity_params(activities))
        end = conn.execute(
            "SELECT max(occurred_at) FROM ont.process_event WHERE ts_quality = 'OK'"
        ).fetchone()
        if end is None or end[0] is None:
            raise RuntimeError("no OK event in ont.process_event: cannot set feat.build.data_end")
        data_end = cast(datetime, end[0])
        counted = conn.execute("SELECT count(*) FROM feat.item_facts").fetchone()
        if counted is None:
            raise RuntimeError("count(*) returned no row")
        conn.execute(
            "INSERT INTO feat.build (name, data_fingerprint, data_end, rows_out, built_at) "
            "VALUES (%s, %s, %s, %s, now()) ON CONFLICT (name) DO UPDATE SET "
            "data_fingerprint = EXCLUDED.data_fingerprint, data_end = EXCLUDED.data_end, "
            "rows_out = EXCLUDED.rows_out, built_at = EXCLUDED.built_at",
            (BUILD_NAME, fp, data_end, int(counted[0])),
        )
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return True, data_end


def stream(
    conn: Conn,
    sql_file: str,
    params: Mapping[str, object],
    itersize: int = 20_000,
) -> Iterator[dict[str, object]]:
    """The rows of a feature SQL file, streamed through a server-side cursor in batches."""
    name = f"ct_stream_{next(_cursor_ids)}"
    with conn.cursor(name=name, row_factory=dict_row) as cursor:
        cursor.itersize = itersize
        cursor.execute(read_sql(sql_file), dict(params))
        for row in cursor:
            yield cast(dict[str, object], row)


def classes(conn: Conn) -> dict[tuple[str, str], str]:
    """ont.property: (object type, property name) -> provenance class."""
    rows = conn.execute(
        "SELECT object_type, name, provenance_class FROM ont.property ORDER BY object_type, name"
    ).fetchall()
    return {(str(row[0]), str(row[1])): str(row[2]) for row in rows}
