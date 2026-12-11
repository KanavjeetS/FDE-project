"""The provenance catalog of the p2p pack, read from the migration (Phase 2, task 2.12; plan:91-92).

`uv run python -m ct_dataplane.bridge.provenance export` writes packs/p2p/provenance.yaml from
the ont.property rows in infra/postgres/migrations/0006_ont.sql. It reads the file, not a database,
so the output is byte-stable and the parity test can regenerate it on every PR. The file is
generated: edit the migration and run the export.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[4]
MIGRATION: Final[Path] = REPO_ROOT / "infra" / "postgres" / "migrations" / "0006_ont.sql"
PACK_PROVENANCE: Final[Path] = REPO_ROOT / "packs" / "p2p" / "provenance.yaml"
PACK_VERSION: Final[str] = "0.2.0"

# Tables that are not object types: the link table and the crosswalk; property is the catalog.
NON_OBJECT_TABLES: Final[frozenset[str]] = frozenset({"property", "event_object", "external_id"})

_CATALOG_ROW_RE = re.compile(
    r"\('(\w+)', '(\w+)', '([^']+)', '(\w+)', '(\w+)', NULL, (NULL|'[^']*')\)"
)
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


def export_text(sql: str) -> str:
    """The provenance.yaml text for the migration. Sorted keys, so the output is byte-stable."""
    grouped: dict[str, list[CatalogRow]] = {}
    for row in parse_catalog(sql):
        grouped.setdefault(row.object_type, []).append(row)
    tables = sorted(table for table in parse_tables(sql) if table not in NON_OBJECT_TABLES)

    lines = [
        "# Generated from infra/postgres/migrations/0006_ont.sql. Do not edit.",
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
    PACK_PROVENANCE.write_text(export_text(MIGRATION.read_text(encoding="utf-8")), encoding="utf-8")
    sys.stdout.write(f"wrote {PACK_PROVENANCE}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
