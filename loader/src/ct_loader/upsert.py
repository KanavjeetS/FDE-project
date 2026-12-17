"""Set-based upserts for the loader (Phase 3, task 3.2; used by 3.4, 3.5 and 3.8).

The pattern: COPY the rows into a temp table, then one INSERT ... ON CONFLICT statement moves them
into the target. A row is written only when its compare columns differ, so an unchanged row keeps
the _load_id of the run that last changed it. Nothing is deleted: rows the source no longer has are
counted as stale.

Identifiers (tables, columns) are checked against a plain-name pattern before they are formatted
into SQL. No data value is ever formatted into SQL: values travel as COPY rows or as parameters.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from itertools import islice
from typing import Final

import psycopg

from ct_dataplane.bridge.keys import make_key
from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES, ont_hash
from ct_dataplane.bridge.provenance import camel_case
from ct_loader.runlog import TableCounts

Cursor = psycopg.Cursor[tuple[object, ...]]

ORG_ID: Final[str] = make_key("org", "ct", "main")
ANALYZE_ABOVE: Final[int] = 10_000
COPY_BATCH: Final[int] = 10_000
_IDENT: Final[re.Pattern[str]] = re.compile(r"[a-z_][a-z0-9_.]*")


def _ident(name: str) -> str:
    if not _IDENT.fullmatch(name):
        raise ValueError(f"not a plain SQL identifier: {name!r}")
    return name


def _names(values: str | Sequence[str]) -> tuple[str, ...]:
    names = (values,) if isinstance(values, str) else tuple(values)
    return tuple(_ident(name) for name in names)


def _int_row(row: tuple[object, ...] | None) -> tuple[int, ...]:
    if row is None:
        raise RuntimeError("the statement returned no row")
    values: list[int] = []
    for value in row:
        if not isinstance(value, int):
            raise RuntimeError(f"expected integers from the statement, got {value!r}")
        values.append(value)
    return tuple(values)


def temp_like(cur: Cursor, table: str) -> str:
    """Create `tmp_<schema>_<name>` as a copy of `table` (defaults included), dropped at commit."""
    _ident(table)
    temp = "tmp_" + table.replace(".", "_")
    cur.execute(f"DROP TABLE IF EXISTS pg_temp.{temp}")
    cur.execute(f"CREATE TEMP TABLE {temp} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
    return temp


def copy_rows(
    cur: Cursor,
    temp: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[object]],
) -> int:
    """COPY the rows into `temp` (only `columns`); returns how many were written.

    JSON values must be passed as psycopg Jsonb.

    `rows` may be lazy, from a server-side cursor on the same connection. An open COPY holds the
    connection, so a batch is read first and only then copied; reading inside the COPY deadlocks.
    """
    _ident(temp)
    names = _names(columns)
    statement = f"COPY {temp} ({', '.join(names)}) FROM STDIN"
    source = iter(rows)
    written = 0
    while batch := list(islice(source, COPY_BATCH)):
        with cur.copy(statement) as copy:
            for row in batch:
                copy.write_row(row)
        written += len(batch)
    return written


def merge_sql(
    *,
    target: str,
    temp: str,
    columns: str | Sequence[str],
    key: str | Sequence[str],
    compare: str | Sequence[str],
    keep_on_update: str | Sequence[str] = (),
) -> str:
    """The one statement behind merge(). It returns (inserted, updated, staged) in one row.

    Every column except the key and the keep_on_update columns is set on update, and only when the
    compare columns differ. With no column left to set, the conflicting rows are left alone.
    """
    _ident(target)
    _ident(temp)
    cols = _names(columns)
    keys = _names(key)
    if not keys:
        raise ValueError("a merge needs at least one key column")
    missing = [name for name in keys if name not in cols]
    if missing:
        raise ValueError(f"key column not in the column list: {missing[0]}")
    compared = _names(compare)
    kept = set(_names(keep_on_update))
    settable = [name for name in cols if name not in keys and name not in kept]

    key_list = ", ".join(keys)
    column_list = ", ".join(cols)
    if settable:
        sets = ", ".join(f"{name} = EXCLUDED.{name}" for name in settable)
        old = ", ".join(f"o.{name}" for name in compared)
        new = ", ".join(f"EXCLUDED.{name}" for name in compared)
        on_conflict = (
            f"ON CONFLICT ({key_list}) DO UPDATE SET {sets}\n"
            f"    WHERE ({old}) IS DISTINCT FROM ({new})"
        )
    else:
        on_conflict = f"ON CONFLICT ({key_list}) DO NOTHING"
    return (
        "WITH up AS (\n"  # noqa: S608
        f"    INSERT INTO {target} AS o ({column_list})\n"
        f"    SELECT {column_list} FROM {temp}\n"
        f"    {on_conflict}\n"
        "    RETURNING (xmax = 0) AS ins\n"
        ")\n"
        "SELECT count(*) FILTER (WHERE ins), count(*) FILTER (WHERE NOT ins), "
        f"(SELECT count(*) FROM {temp}) FROM up;"
    )


def merge(
    cur: Cursor,
    *,
    target: str,
    temp: str,
    columns: str | Sequence[str],
    key: str | Sequence[str],
    compare: str | Sequence[str],
    keep_on_update: str | Sequence[str] = (),
) -> TableCounts:
    """Move the temp rows into `target`. ANALYZE runs first on a temp table above 10,000 rows."""
    sql = merge_sql(
        target=target,
        temp=temp,
        columns=columns,
        key=key,
        compare=compare,
        keep_on_update=keep_on_update,
    )
    cur.execute(f"SELECT count(*) FROM {temp}")  # noqa: S608
    staged_before = _int_row(cur.fetchone())[0]
    if staged_before > ANALYZE_ABOVE:
        cur.execute(f"ANALYZE {temp}")
    cur.execute(sql)
    inserted, updated, staged = _int_row(cur.fetchone())
    return TableCounts(inserted=inserted, updated=updated, unchanged=staged - inserted - updated)


def stale(
    cur: Cursor,
    *,
    target: str,
    temp: str,
    key: str | Sequence[str],
    scope_sql: str,
) -> int:
    """Rows of `target` in scope whose key the temp table does not have. Counted, never deleted.

    `scope_sql` is a SQL condition written in code (for example `_src_system = 'bpi'`), never data.
    """
    _ident(target)
    _ident(temp)
    keys = _names(key)
    if not keys:
        raise ValueError("a stale count needs at least one key column")
    joins = " AND ".join(f"t.{name} = s.{name}" for name in keys)
    cur.execute(
        f"SELECT count(*) FROM {target} AS t WHERE {scope_sql} AND NOT EXISTS "  # noqa: S608
        f"(SELECT 1 FROM {temp} AS s WHERE {joins})"
    )
    return _int_row(cur.fetchone())[0]


def hash_row(type_name: str, row: Mapping[str, object]) -> str:
    """The _ont_hash of one ontology row. snake_case columns map to the camelCase properties of
    the type; links and loader bookkeeping are not part of the hash and are dropped."""
    schema = OBJECT_PROPERTIES[type_name]
    props = {
        camel_case(column): value for column, value in row.items() if camel_case(column) in schema
    }
    return ont_hash(type_name, props)


def ensure_org(cur: Cursor, *, load_id: str, loaded_at: datetime) -> TableCounts:
    """Upsert the one ont.organization row (`org.ct.main`, name 'Control Tower')."""
    row: dict[str, object] = {
        "id": ORG_ID,
        "_src_system": "ct",
        "_src_record_id": "main",
        "name": "Control Tower",
        "_load_id": load_id,
        "_loaded_at": loaded_at,
    }
    row["_ont_hash"] = hash_row("Organization", row)
    columns = tuple(row)
    temp = temp_like(cur, "ont.organization")
    copy_rows(cur, temp, columns, [tuple(row[name] for name in columns)])
    return merge(
        cur,
        target="ont.organization",
        temp=temp,
        columns=columns,
        key="id",
        compare=("_ont_hash",),
    )
