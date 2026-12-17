"""Shared helpers of the synthetic layer (Phase 3, task 3.9; spec §0 rule 1, §2.3).

Determinism: every value is a pure function of (seed, generator, version, key, slot). A draw is
sha256 of that text, so a row's values do not depend on row order, batch size or other rows.
Nothing here reads the clock or uses random numbers. The seed itself is never stored or printed:
only its fingerprint is (sha256(b"ct-seed|" + seed)[:16]).

Writes: apply_updates changes only the given columns of rows that exist, and counts what changed;
insert_or_update inserts or updates whole rows through upsert.merge. Identifiers are checked
against a plain-name pattern before they are formatted into SQL; values travel as COPY rows or
parameters.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import chain
from statistics import NormalDist
from typing import Final

import psycopg

from ct_loader.runlog import TableCounts
from ct_loader.upsert import copy_rows, merge, temp_like

Cursor = psycopg.Cursor[tuple[object, ...]]

SEED_ENV: Final[str] = "CT_SYNTH_SEED"
_TABLE: Final[re.Pattern[str]] = re.compile(r"ont\.[a-z_][a-z0-9_]*")
_NAME: Final[re.Pattern[str]] = re.compile(r"[a-z_][a-z0-9_]*")
_NOT_UPDATABLE: Final[frozenset[str]] = frozenset({"id", "_ont_hash", "_load_id", "_loaded_at"})


class SynthError(RuntimeError):
    """A synthetic-layer step cannot run. Messages name variables, never their values."""


# --- seeds and draws ----------------------------------------------------------------------------


def seed_from_env(env: Mapping[str, str]) -> str:
    """The seed in CT_SYNTH_SEED. Missing or blank is refused (the value is never shown)."""
    value = env.get(SEED_ENV, "")
    if not value.strip():
        raise SynthError(f"{SEED_ENV} is not set")
    return value


def fingerprint(seed: str) -> str:
    """The only form of the seed that is stored: 16 hex characters."""
    return hashlib.sha256(b"ct-seed|" + seed.encode("utf-8")).hexdigest()[:16]


def draw(seed: str, generator: str, version: str, key: str, slot: int = 0) -> float:
    """A uniform value in [0, 1) that depends on nothing but its arguments."""
    material = f"{seed}|{generator}|{version}|{key}|{slot}".encode()
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big") / 2**64


def pick[T](
    seed: str,
    generator: str,
    version: str,
    key: str,
    options: Sequence[T],
    slot: int = 0,
) -> T:
    """One of `options`, chosen uniformly by the draw."""
    if not options:
        raise ValueError("pick needs at least one option")
    index = int(draw(seed, generator, version, key, slot) * len(options))
    return options[index]


def weighted[T](
    seed: str,
    generator: str,
    version: str,
    key: str,
    weights: Sequence[tuple[T, Decimal]],
    slot: int = 0,
) -> T:
    """One of the values, by cumulative weight in the given order. Weights must sum to exactly 1."""
    if any(weight < 0 for _, weight in weights):
        raise ValueError("weights must not be negative")
    if sum((weight for _, weight in weights), Decimal(0)) != Decimal(1):
        raise ValueError("weights must sum to exactly 1")
    point = Decimal(draw(seed, generator, version, key, slot))
    cumulative = Decimal(0)
    for value, weight in weights:
        cumulative += weight
        if point < cumulative:
            return value
    return weights[-1][0]


def lognormal(
    seed: str,
    generator: str,
    version: str,
    key: str,
    median: float,
    sigma: float,
    slot: int = 0,
) -> float:
    """A lognormal value with the given median; the draw is kept away from 0 and 1."""
    point = draw(seed, generator, version, key, slot)
    z = NormalDist().inv_cdf(min(max(point, 1e-12), 1 - 1e-12))
    return median * math.exp(sigma * z)


def bottom_k(
    seed: str,
    generator: str,
    version: str,
    keys: Iterable[str],
    k: int,
) -> list[str]:
    """The k keys with the smallest draw (ties by key), sorted by (draw, key)."""
    if k < 0:
        raise ValueError("k must not be negative")
    ranked = sorted((draw(seed, generator, version, key), key) for key in set(keys))
    return [key for _, key in ranked[:k]]


# --- output hash --------------------------------------------------------------------------------


class OutputHash:
    """sha256 over the output rows, independent of the order they were added in."""

    def __init__(self) -> None:
        self._lines: list[tuple[str, str]] = []

    def add(self, key: str, values: Mapping[str, object]) -> None:
        line = json.dumps(
            [key, values],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
        self._lines.append((key, line))

    def hexdigest(self) -> str:
        digest = hashlib.sha256()
        for _, line in sorted(self._lines):
            digest.update(line.encode("utf-8") + b"\n")
        return digest.hexdigest()


# --- set-based writes ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GenResult:
    name: str
    version: str
    counts: Mapping[str, TableCounts]
    rows_out: int
    output_sha256: str
    params: Mapping[str, object]


def _check_table(table: str) -> str:
    if not _TABLE.fullmatch(table):
        raise ValueError(f"not an ont table name: {table!r}")
    return table


def _check_columns(columns: Sequence[str]) -> tuple[str, ...]:
    names = tuple(columns)
    if not names:
        raise ValueError("an update needs at least one column")
    for name in names:
        if not _NAME.fullmatch(name) or name in _NOT_UPDATABLE:
            raise ValueError(f"not an updatable column: {name!r}")
    return names


def _temp_name(table: str) -> str:
    return "tmp_" + _check_table(table).replace(".", "_") + "_upd"


def update_sql(table: str, temp: str, columns: Sequence[str]) -> str:
    """The UPDATE behind apply_updates: only rows whose columns or _ont_hash differ are written."""
    _check_table(table)
    if not _NAME.fullmatch(temp):
        raise ValueError(f"not a plain SQL identifier: {temp!r}")
    names = _check_columns(columns)
    sets = ", ".join(f"{name} = s.{name}" for name in names)
    old = ", ".join(f"o.{name}" for name in (*names, "_ont_hash"))
    new = ", ".join(f"s.{name}" for name in (*names, "_ont_hash"))
    return (
        f"UPDATE {table} AS o SET {sets}, _ont_hash = s._ont_hash, "  # noqa: S608
        "_load_id = %(load_id)s, _loaded_at = %(loaded_at)s "
        f"FROM {temp} AS s WHERE o.id = s.id AND ({old}) IS DISTINCT FROM ({new})"
    )


def _staged(
    rows: Iterable[tuple[str, Mapping[str, object]]],
    names: tuple[str, ...],
) -> Iterator[tuple[object, ...]]:
    for row_id, values in rows:
        yield (row_id, *(values[name] for name in names), values["_ont_hash"])


def apply_updates(
    cur: Cursor,
    *,
    table: str,
    columns: Sequence[str],
    rows: Iterable[tuple[str, Mapping[str, object]]],
    load_id: str,
    loaded_at: datetime,
) -> TableCounts:
    """Set the given columns (and _ont_hash) of existing rows where they differ.

    Each row is (id, {column: value, ..., "_ont_hash": hash}). Rows whose id does not exist are not
    inserted; they count as unchanged, so the generator must feed only existing rows.
    """
    names = _check_columns(columns)
    temp = _temp_name(table)
    statement = update_sql(table, temp, names)
    column_list = ", ".join(names)
    cur.execute(f"DROP TABLE IF EXISTS {temp}")
    # Identifiers were checked above; no data value is formatted into this statement.
    create_temp = (
        f"CREATE TEMP TABLE {temp} ON COMMIT DROP AS "  # noqa: S608
        f"SELECT id, {column_list}, _ont_hash FROM {table} WITH NO DATA"
    )
    cur.execute(create_temp)
    staged = copy_rows(cur, temp, ("id", *names, "_ont_hash"), _staged(rows, names))
    cur.execute(statement, {"load_id": load_id, "loaded_at": loaded_at})
    updated = cur.rowcount
    return TableCounts(inserted=0, updated=updated, unchanged=staged - updated)


def insert_or_update(
    cur: Cursor,
    *,
    table: str,
    rows: Iterable[Mapping[str, object]],
    load_id: str,
    loaded_at: datetime,
    link_columns: Sequence[str],
) -> TableCounts:
    """Insert whole rows, or update them when _ont_hash or a link column differs (upsert.merge).

    Every row carries every column of the table (the caller computes _ont_hash). The loader's
    _load_id and _loaded_at are set here. Link columns are compared too, because they are not part
    of _ont_hash.
    """
    _check_table(table)
    iterator = iter(rows)
    first = next(iterator, None)
    if first is None:
        return TableCounts(inserted=0, updated=0, unchanged=0)
    head = {**first, "_load_id": load_id, "_loaded_at": loaded_at}
    columns = tuple(head)
    temp = temp_like(cur, table)

    def staged() -> Iterator[tuple[object, ...]]:
        for row in chain([first], iterator):
            full = {**row, "_load_id": load_id, "_loaded_at": loaded_at}
            if set(full) != set(columns):
                raise ValueError("every row must carry the same columns")
            yield tuple(full[name] for name in columns)

    copy_rows(cur, temp, columns, staged())
    return merge(
        cur,
        target=table,
        temp=temp,
        columns=columns,
        key="id",
        compare=("_ont_hash", *link_columns),
    )


def stream(
    cur_factory: Callable[[], psycopg.ServerCursor[tuple[object, ...]]],
    query: str,
    params: Mapping[str, object],
    itersize: int = 50_000,
) -> Iterator[dict[str, object]]:
    """Rows of a query as {column: value}, read through a server-side (named) cursor.

    The caller passes a factory that makes a named cursor, so memory stays bounded by itersize.
    """
    cur = cur_factory()
    try:
        cur.itersize = itersize
        cur.execute(query, params)
        names = [column.name for column in cur.description or []]
        for row in cur:
            yield dict(zip(names, row, strict=True))
    finally:
        cur.close()


def record_run(
    cur: Cursor,
    *,
    load_id: str,
    generator: str,
    version: str,
    seed_fp: str,
    params: Mapping[str, object],
    rows_out: int,
    output_sha256: str,
    counts: Mapping[str, TableCounts],
    finished_at: datetime,
) -> None:
    """One stg.syn_run row per generator per run. `params` must never hold the seed."""
    body = {
        table: {"inserted": count.inserted, "updated": count.updated, "unchanged": count.unchanged}
        for table, count in counts.items()
    }
    cur.execute(
        "INSERT INTO stg.syn_run (load_id, generator, version, seed_fingerprint, params, "
        "rows_out, output_sha256, counts, finished_at) "
        "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s)",
        (
            load_id,
            generator,
            version,
            seed_fp,
            json.dumps(dict(params), sort_keys=True, default=str),
            rows_out,
            output_sha256,
            json.dumps(body, sort_keys=True),
            finished_at,
        ),
    )
