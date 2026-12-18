"""The provenance catalog of the p2p pack, replayed from the migrations (tasks 2.12 and 3.13).

`uv run python -m ct_dataplane.bridge.provenance export` writes packs/p2p/provenance.yaml. The
catalog is the ont.property rows of 0006_ont.sql, then the rows of every later migration that
writes ont.property, applied in file-name order: the catalog after `make db-migrate`. An INSERT
... ON CONFLICT (object_type, name) DO UPDATE adds its rows or, on a conflict, updates the columns
of its SET list. An UPDATE that changes only source_system, source_field or transform_ref is not
replayed (the pack carries none of them); an UPDATE that changes datatype or provenance_class is
refused. It reads the files, never a database, so the output is byte-stable and the parity test
can regenerate it on every PR. The file is generated: edit a migration and run the export.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[4]
MIGRATIONS_DIR: Final[Path] = REPO_ROOT / "infra" / "postgres" / "migrations"
BASE_MIGRATION: Final[str] = "0006_ont.sql"
MIGRATION: Final[Path] = MIGRATIONS_DIR / BASE_MIGRATION
PACK_PROVENANCE: Final[Path] = REPO_ROOT / "packs" / "p2p" / "provenance.yaml"
PACK_VERSION: Final[str] = "0.2.0"

# Tables that are not object types: the link table and the crosswalk; property is the catalog.
NON_OBJECT_TABLES: Final[frozenset[str]] = frozenset({"property", "event_object", "external_id"})
# The columns of a catalog row that the pack carries. An UPDATE of either cannot be replayed.
_CLASS_COLUMNS: Final[frozenset[str]] = frozenset({"datatype", "provenance_class"})

_CATALOG_ROW_RE = re.compile(
    r"\('(\w+)', '(\w+)', '([^']+)', '(\w+)', '(\w+)', NULL, (NULL|'[^']*')\)"
)
_ROW_START_RE = re.compile(r"^\s*\(", re.MULTILINE)
_INSERT_HEAD_RE = re.compile(r"\bINSERT INTO ont\.property\b")
_INSERT_RE = re.compile(
    r"INSERT INTO ont\.property \([^)]*\) VALUES(?P<rows>.*?)"
    r"ON CONFLICT \(object_type, name\) DO UPDATE SET(?P<set>[^;]*);",
    re.DOTALL,
)
_SET_COLUMN_RE = re.compile(r"(\w+) = EXCLUDED\.\w+")
_UPDATE_HEAD_RE = re.compile(r"\bUPDATE ont\.property\b")
_UPDATE_RE = re.compile(r"\bUPDATE ont\.property\b(?P<body>[^;]*);")
_UPDATE_SET_RE = re.compile(r"\bSET\s+(?P<set>.*?)\s+(?:FROM|WHERE)\b", re.DOTALL)
_ASSIGNED_RE = re.compile(r"(\w+)\s*=")
_WRITES_CATALOG_RE = re.compile(r"\b(?:INSERT INTO|UPDATE) ont\.property\b")
_TABLE_RE = re.compile(r"CREATE TABLE IF NOT EXISTS ont\.(\w+) \((.*?)\n\);", re.DOTALL)
_COLUMN_RE = re.compile(
    r'^\s+"?(\w+)"?\s+(text|boolean|integer|date|timestamptz|numeric\(18,2\))( NOT NULL)?,?$'
)
_CHECK_IN_RE = re.compile(r"CHECK \((\w+) IN \(([^)]*)\)\)")


@dataclass(frozen=True)
class CatalogRow:
    object_type: str
    name: str
    datatype: str
    provenance_class: str
    source_system: str
    source_field: str | None
    transform_ref: str | None


@dataclass(frozen=True)
class Column:
    name: str
    sql_type: str
    not_null: bool


@dataclass(frozen=True)
class Migration:
    name: str
    sql: str


def read_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """The base migration, then each later migration that writes ont.property, in name order."""
    migrations = [
        Migration(BASE_MIGRATION, (directory / BASE_MIGRATION).read_text(encoding="utf-8"))
    ]
    for path in sorted(directory.glob("*.sql")):
        if path.name <= BASE_MIGRATION:
            continue
        sql = path.read_text(encoding="utf-8")
        if _WRITES_CATALOG_RE.search(sql):
            migrations.append(Migration(path.name, sql))
    return migrations


def parse_catalog(sql: str) -> list[CatalogRow]:
    """Every ont.property row written by the migration, in file order."""
    rows: list[CatalogRow] = []
    for match in _CATALOG_ROW_RE.finditer(sql):
        table, name, datatype, provenance_class, source_system, transform = match.groups()
        rows.append(
            CatalogRow(
                object_type=table,
                name=name,
                datatype=datatype,
                provenance_class=provenance_class,
                source_system=source_system,
                source_field=None,
                transform_ref=None if transform == "NULL" else transform.strip("'"),
            )
        )
    return rows


def replay_catalog(migrations: Sequence[Migration]) -> list[CatalogRow]:
    """The catalog after the migrations, applied in the order given (the first one is the base).

    An INSERT adds each row whose (object_type, name) is new. On a conflict it updates the columns
    of its SET list from the inserted row, as ON CONFLICT DO UPDATE does. An UPDATE of ont.property
    is replayed as nothing when it sets only columns the pack does not carry; one that sets datatype
    or provenance_class raises, because the replay does not evaluate its WHERE clause.
    """
    catalog: dict[tuple[str, str], CatalogRow] = {}
    for migration in migrations:
        if len(_INSERT_RE.findall(migration.sql)) != len(_INSERT_HEAD_RE.findall(migration.sql)):
            raise ValueError(
                f"{migration.name}: an INSERT INTO ont.property is not INSERT ... ON CONFLICT "
                "(object_type, name) DO UPDATE SET; the replay cannot read it"
            )
        for insert in _INSERT_RE.finditer(migration.sql):
            rows = parse_catalog(insert.group("rows"))
            if len(rows) != len(_ROW_START_RE.findall(insert.group("rows"))):
                raise ValueError(
                    f"{migration.name}: could not read every row of an ont.property INSERT"
                )
            set_columns = _SET_COLUMN_RE.findall(insert.group("set"))
            for row in rows:
                key = (row.object_type, row.name)
                current = catalog.get(key)
                if current is None:
                    catalog[key] = row
                else:
                    updates = {column: getattr(row, column) for column in set_columns}
                    catalog[key] = replace(current, **updates)
        if len(_UPDATE_RE.findall(migration.sql)) != len(_UPDATE_HEAD_RE.findall(migration.sql)):
            raise ValueError(
                f"{migration.name}: an UPDATE ont.property is not in a form the replay reads"
            )
        for update in _UPDATE_RE.finditer(migration.sql):
            set_clause = _UPDATE_SET_RE.search(update.group("body"))
            if set_clause is None:
                raise ValueError(f"{migration.name}: an UPDATE ont.property has no readable SET")
            assigned = set(_ASSIGNED_RE.findall(set_clause.group("set")))
            if assigned & _CLASS_COLUMNS:
                refused = sorted(assigned & _CLASS_COLUMNS)
                raise ValueError(
                    f"{migration.name}: UPDATE ont.property sets {refused}; the replay handles "
                    "only INSERT ... ON CONFLICT rows for those columns"
                )
    return list(catalog.values())


def parse_tables(sql: str) -> dict[str, list[Column]]:
    """Each ont table's columns, in declaration order, with SQL type and NOT NULL."""
    tables: dict[str, list[Column]] = {}
    for match in _TABLE_RE.finditer(sql):
        columns: list[Column] = []
        for line in match.group(2).splitlines():
            column = _COLUMN_RE.match(line)
            if column is not None:
                columns.append(
                    Column(
                        name=column.group(1),
                        sql_type=column.group(2),
                        not_null=column.group(3) is not None,
                    )
                )
        tables[match.group(1)] = columns
    return tables


def parse_check_lists(sql: str) -> dict[str, dict[str, tuple[str, ...]]]:
    """Per table and column, the values of each `CHECK (col IN (...))` (the enum constraints)."""
    checks: dict[str, dict[str, tuple[str, ...]]] = {}
    for match in _TABLE_RE.finditer(sql):
        table_checks: dict[str, tuple[str, ...]] = {}
        for check in _CHECK_IN_RE.finditer(match.group(2)):
            values = tuple(value.strip().strip("'") for value in check.group(2).split(","))
            table_checks[check.group(1)] = values
        checks[match.group(1)] = table_checks
    return checks


def camel_case(column: str) -> str:
    """The ODL property name of a column: drop one leading underscore, then snake to camel."""
    parts = column.removeprefix("_").split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def pascal_case(table: str) -> str:
    """The ODL type name of an object table: purchase_order to PurchaseOrder."""
    return "".join(part[:1].upper() + part[1:] for part in table.split("_"))


def export_text(migrations: Sequence[Migration]) -> str:
    """The provenance.yaml text for the migrations. Tables come from the base migration, classes
    from replay_catalog. Sorted keys, so the output is byte-stable."""
    base = migrations[0]
    known_tables = parse_tables(base.sql)
    tables = sorted(table for table in known_tables if table not in NON_OBJECT_TABLES)
    grouped: dict[str, list[CatalogRow]] = {}
    for row in replay_catalog(migrations):
        if row.object_type not in known_tables:
            raise ValueError(
                f"catalog row {row.object_type}.{row.name}: no such table in {base.name}"
            )
        grouped.setdefault(row.object_type, []).append(row)

    names = ", ".join(migration.name for migration in migrations)
    lines = [
        f"# Generated from infra/postgres/migrations/{names}. Do not edit.",
        f"version: {PACK_VERSION}",
        "objectTypes:",
    ]
    for table in sorted(tables, key=pascal_case):
        properties: list[str] = []
        links: list[str] = []
        for row in sorted(grouped.get(table, []), key=lambda r: camel_case(r.name)):
            if row.datatype.startswith("link:"):
                links.append(
                    f"      {row.datatype.removeprefix('link:')}: "
                    f"{{column: {row.name}, class: {row.provenance_class}}}"
                )
            else:
                properties.append(
                    f"      {camel_case(row.name)}: {{column: {row.name}, "
                    f"datatype: {row.datatype}, class: {row.provenance_class}}}"
                )
        lines.append(f"  {pascal_case(table)}:")
        lines.append(f"    table: {table}")
        lines.append("    properties:" if properties else "    properties: {}")
        lines.extend(properties)
        lines.append("    links:" if links else "    links: {}")
        lines.extend(links)

    lines.append("tables:")
    for table in ("event_object", "external_id"):
        lines.append(f"  {table}:")
        for row in sorted(grouped.get(table, []), key=lambda r: r.name):
            lines.append(
                f"    {row.name}: {{datatype: {row.datatype}, class: {row.provenance_class}}}"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if argv != ["export"]:
        sys.stderr.write("usage: python -m ct_dataplane.bridge.provenance export\n")
        return 2
    PACK_PROVENANCE.write_text(export_text(read_migrations()), encoding="utf-8")
    sys.stdout.write(f"wrote {PACK_PROVENANCE}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
