"""Reads ont for the bridge (Phase 2, task 2.17; spec section 2.3).

`OntReader.open` logs in as the application role (ct_app), starts one REPEATABLE READ, READ ONLY
transaction and assumes the bridge role ct_bridge (SELECT on ont, nothing else). Every page of the
run is read in that one snapshot, so an object and the link that points to it are seen at the
same instant. Pages are keyset pages (`WHERE id > last ORDER BY id LIMIT n`), never OFFSET.

Identifiers come only from the mapping (a table or FK column outside it is refused); values are
bound parameters.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from psycopg import Connection, Error, IsolationLevel, sql

from ct_dataplane.bridge.fixture import COLUMNS, FK_LINK_COLUMNS
from ct_dataplane.bridge.mapping import BRIDGED_OBJECT_TABLES
from ct_dataplane.bridge.slice import FIXTURE_GUARD, SLICE_WHERE, Slice
from ct_dataplane.db import connect_app

ROLE: Final[str] = "ct_bridge"
DEFAULT_PAGE: Final[int] = 1000


class OntAccessError(RuntimeError):
    """ct_app cannot read ont as ct_bridge (exit 2: run `make db-migrate`). Names no secret."""


@dataclass(frozen=True)
class Page:
    rows: tuple[dict[str, object], ...]


class OntReader:
    def __init__(
        self,
        conn: Connection[tuple[object, ...]],
        page_size: int = DEFAULT_PAGE,
        slice: Slice | None = None,
    ) -> None:
        if not 1 <= page_size <= DEFAULT_PAGE:
            raise ValueError(f"page_size must be 1..{DEFAULT_PAGE}: {page_size}")
        self._conn = conn
        self._page_size = page_size
        self._slice = slice

    @classmethod
    def open(
        cls,
        values: Mapping[str, str],
        page_size: int = DEFAULT_PAGE,
        slice: Slice | None = None,
    ) -> OntReader:
        """Log in as ct_app, open the snapshot. Raises OntAccessError if ct_bridge is refused."""
        conn = connect_app(values)
        try:
            conn.isolation_level = IsolationLevel.REPEATABLE_READ
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL ROLE {ROLE}")
                cur.execute("SELECT current_user")
                row = cur.fetchone()
        except Error as error:
            conn.rollback()
            conn.close()
            raise OntAccessError(
                f"ct_app cannot SET ROLE {ROLE} ({type(error).__name__}): run make db-migrate"
            ) from None
        if row is None or row[0] != ROLE:
            conn.rollback()
            conn.close()
            raise OntAccessError(f"ct_app cannot SET ROLE {ROLE}: run make db-migrate")
        return cls(conn, page_size, slice)

    def __enter__(self) -> OntReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self._conn.rollback()
        self._conn.close()

    def objects(self, table: str) -> Iterator[dict[str, object]]:
        """Every row of a bridged object table, by id, as column -> value."""
        if table not in BRIDGED_OBJECT_TABLES:
            raise ValueError(f"not a bridged table: {table}")
        columns = COLUMNS[table]
        id_at = columns.index("id")
        after: str | None = None
        while True:
            rows = self._page(table, columns, after, fk=None)
            for values in rows:
                yield dict(zip(columns, values, strict=True))
            if len(rows) < self._page_size:
                return
            after = str(rows[-1][id_at])

    def links(self, table: str, fk_column: str) -> Iterator[tuple[str, str]]:
        """(id, FK value) of every row whose FK is set: one link per row (spec 1.3)."""
        if table not in BRIDGED_OBJECT_TABLES:
            raise ValueError(f"not a bridged table: {table}")
        if fk_column not in FK_LINK_COLUMNS.get(table, ()):
            raise ValueError(f"not a link column of {table}: {fk_column}")
        after: str | None = None
        while True:
            rows = self._page(table, ("id", fk_column), after, fk=fk_column)
            for row_id, fk_value in rows:
                yield str(row_id), str(fk_value)
            if len(rows) < self._page_size:
                return
            after = str(rows[-1][0])

    def organizations(self) -> tuple[str, ...]:
        """The ids of ont.organization, in key order (a slice leaves out fixture organizations)."""
        clauses: list[sql.Composable] = []
        params: dict[str, object] = {}
        if self._slice is not None:
            clauses.append(sql.SQL(FIXTURE_GUARD))
        query = sql.SQL("SELECT {id} FROM {table}{where} ORDER BY {id}").format(
            id=sql.Identifier("id"),
            table=_table("organization"),
            where=_where(clauses),
        )
        with self._conn.cursor() as cur:
            cur.execute(query, params or None)
            return tuple(str(row[0]) for row in cur.fetchall())

    def _page(
        self,
        table: str,
        columns: Sequence[str],
        after: str | None,
        *,
        fk: str | None,
    ) -> list[tuple[object, ...]]:
        select = sql.SQL(", ").join(sql.Identifier(column) for column in columns)
        clauses: list[sql.Composable] = []
        params: dict[str, object] = {}
        if fk is not None:
            clauses.append(sql.SQL("{} IS NOT NULL").format(sql.Identifier(fk)))
        if after is not None:
            clauses.append(sql.SQL("{} > %(after)s").format(sql.Identifier("id")))
            params["after"] = after
        if self._slice is not None:
            clauses.append(sql.SQL("({})").format(sql.SQL(SLICE_WHERE[table])))
            clauses.append(sql.SQL(FIXTURE_GUARD))
            params["po"] = list(self._slice.po_keys)
        query = sql.SQL("SELECT {select} FROM {table}{where} ORDER BY {id} LIMIT %(limit)s").format(
            select=select,
            table=_table(table),
            where=_where(clauses),
            id=sql.Identifier("id"),
        )
        params["limit"] = self._page_size
        with self._conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall()


def _where(clauses: Sequence[sql.Composable]) -> sql.Composable:
    if not clauses:
        return sql.SQL("")
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(clauses)


def _table(name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier("ont"), sql.Identifier(name))
