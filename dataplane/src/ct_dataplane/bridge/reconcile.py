"""Reconciliation: ont against open-foundry, every row and link (Phase 2, task 2.17; spec 2.9).

The bridge's own service account cannot see the objects through the REST API (it holds no viewer
tuples, and lists are capped by OpenFGA), so the open-foundry side is read with SQL, as the
read-only login ct_reconcile (owner decision 1): SELECT on the pack tables only, one tenant.

Per bridged object type, a row is compared on every hashed property. The stored `ont_hash` of the
open-foundry row says what the bridge last sent; the values say what open-foundry holds now:
- stored hash differs from ont, a write-back value differs and an action changed the open-foundry
  row (`action_changed`): held_back (reported, not a failure: the run holds that row back on
  purpose, spec 2.8);
- stored hash equal and only a write-back value differs: pending_write_back (an action changed it
  and ont does not know yet, until Phase 5; not a failure);
- any other difference is a failure: value_drift (including an unbridged ont change to a
  write-back value that no action touched), or hash_mismatch when only the stored hash is off.
A live open-foundry row with no ont row is orphaned; an ont row with no open-foundry row is missing;
one whose open-foundry row is soft-deleted is soft_deleted (the next run revives it).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import psycopg
from psycopg import sql

from ct_dataplane.bridge.fga import RELATION, OrgTupleSync, TupleKey
from ct_dataplane.bridge.fixture import hashed_props
from ct_dataplane.bridge.mapping import (
    BRIDGED_OBJECT_TABLES,
    FGA_TYPE_OF,
    LINKS,
    ORG_TUPLE_FGA_TYPES,
    WRITE_BACK,
    action_changed,
    differing_fields,
    to_fga_type,
)
from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES
from ct_dataplane.bridge.provenance import pascal_case

Row = Mapping[str, object]
OF_PREFIX: Final[str] = "public"


class ReconcileAccessError(RuntimeError):
    """open-foundry cannot be read as ct_reconcile (exit 2). Names a table or role, no secret."""


class OntSource(Protocol):
    def objects(self, table: str) -> Iterable[Row]: ...
    def links(self, table: str, fk_column: str) -> Iterable[tuple[str, str]]: ...
    def organizations(self) -> Sequence[str]: ...


class OfRows(Protocol):
    def objects(self, type_name: str, props: Sequence[str]) -> Mapping[str, Row]: ...
    def pairs(self, link_name: str) -> set[tuple[str, str]]: ...


def of_table(name: str) -> str:
    """The open-foundry table of an object type or a link type (storage snake case, B23)."""
    return to_fga_type(name)


def column_of(prop: str) -> str:
    """The open-foundry column of an ODL property. `id` is the storage key `_id` (B23)."""
    return "_id" if prop == "id" else to_fga_type(prop)


@dataclass(frozen=True)
class TypeReport:
    name: str
    ont: int
    of_live: int
    missing: int
    orphaned: int
    soft_deleted: int
    hash_mismatch: int
    value_drift: int
    pending_write_back: int
    held_back: int


@dataclass(frozen=True)
class LinkReport:
    name: str
    ont: int
    of_live: int
    missing: int
    orphaned: int


@dataclass(frozen=True)
class TupleReport:
    desired: int
    existing: int
    missing: int
    extra: int


@dataclass(frozen=True)
class Report:
    types: tuple[TypeReport, ...]
    links: tuple[LinkReport, ...]
    tuples: TupleReport

    @property
    def clean(self) -> bool:
        """No missing, orphaned, soft-deleted, stale or drifted row, link or tuple. Held and
        pending write-back rows are reported but are not failures (spec 2.9)."""
        return (
            all(
                report.missing == report.orphaned == report.soft_deleted == 0
                and report.hash_mismatch == report.value_drift == 0
                for report in self.types
            )
            and all(link.missing == link.orphaned == 0 for link in self.links)
            and self.tuples.missing == self.tuples.extra == 0
        )


def compare_objects(
    type_name: str,
    ont_rows: Mapping[str, Row],
    of_rows: Mapping[str, Row],
) -> TypeReport:
    """Compares one object type. `ont_rows[id]` holds `ontHash` and the hashed properties;
    `of_rows[id]` holds `deleted`, `ontHash` and the properties that were asked for (spec 2.9)."""
    write_back = frozenset(WRITE_BACK.get(type_name, ()))
    missing = soft_deleted = orphaned = hash_mismatch = value_drift = pending = held = 0
    of_live = sum(1 for row in of_rows.values() if row.get("deleted") is not True)
    for key in ont_rows:
        of_row = of_rows.get(key)
        if of_row is None:
            missing += 1
        elif of_row.get("deleted") is True:
            soft_deleted += 1
    for key, of_row in of_rows.items():
        if key not in ont_rows and of_row.get("deleted") is not True:
            orphaned += 1
    for key, ont_row in ont_rows.items():
        of_row = of_rows.get(key)
        if of_row is None or of_row.get("deleted") is True:
            continue
        differing = differing_fields(type_name, ont_row, of_row)
        changed_write_back = differing & write_back
        other = differing - write_back
        stored_equal = of_row.get("ontHash") == ont_row.get("ontHash")
        if not stored_equal and changed_write_back and action_changed(type_name, key, of_row):
            held += 1  # the same rule as the bridge: an action changed it, ont has moved on
        elif other or (changed_write_back and not stored_equal):
            value_drift += 1  # an unbridged source change is drift, not an action
        elif changed_write_back:
            pending += 1  # stored hash is ont's: only an action can have changed the value
        elif not stored_equal:
            hash_mismatch += 1
    return TypeReport(
        name=type_name,
        ont=len(ont_rows),
        of_live=of_live,
        missing=missing,
        orphaned=orphaned,
        soft_deleted=soft_deleted,
        hash_mismatch=hash_mismatch,
        value_drift=value_drift,
        pending_write_back=pending,
        held_back=held,
    )


def compare_links(
    name: str, ont_pairs: set[tuple[str, str]], of_pairs: set[tuple[str, str]]
) -> LinkReport:
    return LinkReport(
        name=name,
        ont=len(ont_pairs),
        of_live=len(of_pairs),
        missing=len(ont_pairs - of_pairs),
        orphaned=len(of_pairs - ont_pairs),
    )


def reconcile(reader: OntSource, of: OfRows, fga: OrgTupleSync) -> Report:
    """Compares every bridged row, link and org tuple. Reads one snapshot of ont (the reader)."""
    orgs = set(reader.organizations())
    desired: set[TupleKey] = set()
    types: list[TypeReport] = []
    for table in BRIDGED_OBJECT_TABLES:
        type_name = pascal_case(table)
        ont_rows: dict[str, Row] = {}
        for row in reader.objects(table):
            key = str(row["id"])
            ont_rows[key] = {"ontHash": row["_ont_hash"], **hashed_props(table, row)}
            if type_name != "Organization":
                org = str(row["org_id"])
                orgs.add(org)
                desired.add((f"organization:{org}", RELATION, f"{FGA_TYPE_OF[type_name]}:{key}"))
        props = [name for name in OBJECT_PROPERTIES[type_name] if name != "id"]
        types.append(compare_objects(type_name, ont_rows, of.objects(type_name, props)))
    links = [
        compare_links(spec.name, set(reader.links(spec.table, spec.column)), of.pairs(spec.name))
        for spec in LINKS
    ]
    existing = fga.existing(orgs, ORG_TUPLE_FGA_TYPES)
    tuples = TupleReport(
        desired=len(desired),
        existing=len(existing),
        missing=len(desired - existing),
        extra=len(existing - desired),
    )
    return Report(types=tuple(types), links=tuple(links), tuples=tuples)


def _public(table: str) -> sql.Composable:
    """public.<table>: the schema is a constant, the table name is a quoted identifier."""
    return sql.SQL(f"{OF_PREFIX}.") + sql.Identifier(table)


class PgOfRows:
    """open-foundry's tables, read with the read-only ct_reconcile login (spec 2.9, owner 1)."""

    def __init__(self, conn: psycopg.Connection[tuple[object, ...]], tenant: str) -> None:
        self._conn = conn
        self._tenant = tenant

    @classmethod
    def connect(
        cls,
        *,
        host: str,
        port: int,
        dbname: str,
        user: str,
        password: str,
        tenant: str,
    ) -> PgOfRows:
        try:
            conn = psycopg.connect(
                host=host, port=port, dbname=dbname, user=user, password=password
            )
        except psycopg.Error as error:
            raise ReconcileAccessError(
                f"cannot log in as the reconciliation role ({type(error).__name__}): "
                "run make foundry-auth"
            ) from None
        conn.read_only = True
        return cls(conn, tenant)

    def close(self) -> None:
        self._conn.rollback()
        self._conn.close()

    def objects(self, type_name: str, props: Sequence[str]) -> dict[str, Row]:
        """Live rows of one type: `deleted`, `ontHash` and the asked properties, by id."""
        table = of_table(type_name)
        names = ("ontHash", *props)
        select = [
            sql.Identifier("_id"),
            sql.SQL("({} IS NOT NULL)").format(sql.Identifier("_deleted_at")),
            *(sql.Identifier(column_of(name)) for name in names),
        ]
        query = sql.SQL("SELECT {cols} FROM {table} WHERE {tenant} = %s").format(
            cols=sql.SQL(", ").join(select),
            table=_public(table),
            tenant=sql.Identifier("_tenant_id"),
        )
        rows: dict[str, Row] = {}
        for row in self._fetch(table, query, (self._tenant,)):
            record: dict[str, object] = {"deleted": bool(row[1])}
            for name, value in zip(names, row[2:], strict=True):
                record[name] = value
            rows[str(row[0])] = record
        return rows

    def pairs(self, link_name: str) -> set[tuple[str, str]]:
        """(from, to) of the live links of one link type."""
        table = of_table(link_name)
        query = sql.SQL(
            "SELECT {frm}, {to} FROM {table} WHERE {tenant} = %s AND {deleted} IS NULL"
        ).format(
            frm=sql.Identifier("_from_id"),
            to=sql.Identifier("_to_id"),
            table=_public(table),
            tenant=sql.Identifier("_tenant_id"),
            deleted=sql.Identifier("_deleted_at"),
        )
        return {(str(a), str(b)) for a, b in self._fetch(table, query, (self._tenant,))}

    def _fetch(
        self, table: str, query: sql.Composed, params: tuple[object, ...]
    ) -> list[tuple[object, ...]]:
        try:
            with self._conn.cursor() as cur:
                cur.execute(query, params)
                return list(cur.fetchall())
        except psycopg.Error as error:
            raise ReconcileAccessError(
                f"cannot read open-foundry table {table} ({type(error).__name__}): "
                "run make foundry-auth"
            ) from None
