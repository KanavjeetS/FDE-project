"""Offline parity of the p2p pack and the ontology tables (Phase 2, task 2.12; plan:91-92).

The ODL in packs/p2p/schema, the migration infra/postgres/migrations/0006_ont.sql and the
generated packs/p2p/provenance.yaml must agree. The ODL is checked against the 0006 base tables and
rows, which the later catalog migrations do not change in datatype. The committed pack must equal a
fresh export of the replayed catalog (0006 plus the later ont.property migrations). No database is
needed, so this runs on every PR and fails before a bad migration is applied. The live catalog test
(tests/smoke/test_catalog_live.py) closes the loop against the real database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ct_dataplane.bridge.provenance import (
    PACK_VERSION,
    camel_case,
    export_text,
    parse_catalog,
    parse_check_lists,
    parse_tables,
    pascal_case,
    read_migrations,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK = REPO_ROOT / "packs" / "p2p"
MIGRATION = REPO_ROOT / "infra" / "postgres" / "migrations" / "0006_ont.sql"
NOT_OBJECT_TABLES = {"property", "event_object", "external_id"}
PACK_ONLY_TABLE_TYPES = {"Employee", "Email"}  # D7: consent-gated, so not exempt
SQL_TYPE_OF = {
    "ID": "text",
    "String": "text",
    "Boolean": "boolean",
    "Int": "integer",
    "Float": "numeric(18,2)",
    "Date": "date",
    "DateTime": "timestamptz",
}

_TYPE_RE = re.compile(r"^type (\w+) @(objectType|linkType)(?:\(([^)]*)\))? \{$")
_ENUM_RE = re.compile(r"^enum (\w+) \{$")
_FIELD_RE = re.compile(r"^(\w+): (\w+)(!?)(.*)$")


@dataclass(frozen=True)
class OdlField:
    type_name: str
    non_null: bool
    unique: bool


@dataclass(frozen=True)
class OdlLink:
    source: str
    target: str
    cardinality: str
    props: dict[str, OdlField]


@dataclass(frozen=True)
class Pack:
    objects: dict[str, dict[str, OdlField]]
    links: dict[str, OdlLink]
    enums: dict[str, tuple[str, ...]]


def read_pack(directory: Path) -> Pack:
    """A small reader of the ODL subset the pack uses: object and link types and enums."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in sorted(directory.glob("*.odl")))
    objects: dict[str, dict[str, OdlField]] = {}
    links: dict[str, OdlLink] = {}
    enums: dict[str, tuple[str, ...]] = {}
    lines = [line.strip() for line in text.splitlines()]
    index = 0
    while index < len(lines):
        header = lines[index]
        type_match = _TYPE_RE.match(header)
        enum_match = _ENUM_RE.match(header)
        if type_match is None and enum_match is None:
            index += 1
            continue
        body: list[str] = []
        index += 1
        while index < len(lines) and lines[index] != "}":
            if lines[index]:
                body.append(lines[index])
            index += 1
        index += 1
        if enum_match is not None:
            enums[enum_match.group(1)] = tuple(body)
            continue
        assert type_match is not None
        name, kind, args = type_match.group(1), type_match.group(2), type_match.group(3)
        fields: dict[str, OdlField] = {}
        for field_line in body:
            field = _FIELD_RE.match(field_line)
            if field is None:
                continue
            fields[field.group(1)] = OdlField(
                type_name=field.group(2),
                non_null=field.group(3) == "!",
                unique="@unique" in field.group(4),
            )
        if kind == "objectType":
            objects[name] = fields
        else:
            assert args is not None
            source = re.search(r'from: "(\w+)"', args)
            target = re.search(r'to: "(\w+)"', args)
            cardinality = re.search(r"cardinality: (\w+)", args)
            assert source and target and cardinality, name
            links[name] = OdlLink(source.group(1), target.group(1), cardinality.group(1), fields)
    return Pack(objects=objects, links=links, enums=enums)


def _sql() -> str:
    return MIGRATION.read_text(encoding="utf-8")


def _pack_yaml_consent() -> set[str]:
    lines = (PACK / "pack.yaml").read_text(encoding="utf-8").splitlines()
    start = lines.index("  exemptObjectTypes:")
    names: set[str] = set()
    for line in lines[start + 1 :]:
        if not line.startswith("    - "):
            break
        names.add(line.removeprefix("    - ").strip())
    return names


PACK_MODEL = read_pack(PACK / "schema")
SQL_TABLES = parse_tables(_sql())
SQL_CHECKS = parse_check_lists(_sql())
CATALOG = parse_catalog(_sql())


def _by_table() -> dict[str, dict[str, str]]:
    grouped: dict[str, dict[str, str]] = {}
    for row in CATALOG:
        grouped.setdefault(row.object_type, {})[row.name] = row.datatype
    return grouped


CATALOG_BY_TABLE = _by_table()


def test_every_object_table_is_an_odl_object_type_and_back() -> None:
    tables = {table for table in SQL_TABLES if table not in NOT_OBJECT_TABLES}
    assert {pascal_case(table) for table in tables} == set(PACK_MODEL.objects)


def test_every_odl_property_has_exactly_one_catalog_row_and_one_column() -> None:
    for type_name, properties in PACK_MODEL.objects.items():
        table = next(t for t in SQL_TABLES if pascal_case(t) == type_name)
        columns = {camel_case(column.name): column for column in SQL_TABLES[table]}
        assert set(properties) <= set(columns), f"{type_name}: no column for some property"
        for prop_name, odl in properties.items():
            column = columns[prop_name]
            expected = (
                f"enum:{odl.type_name}" if odl.type_name in PACK_MODEL.enums else odl.type_name
            )
            assert CATALOG_BY_TABLE[table][column.name] == expected, f"{type_name}.{prop_name}"
            rows = [row for row in CATALOG if row.object_type == table and row.name == column.name]
            assert len(rows) == 1, f"{type_name}.{prop_name}: {len(rows)} catalog rows"


def test_every_odl_property_has_the_sql_type_and_nullability() -> None:
    for type_name, properties in PACK_MODEL.objects.items():
        table = next(t for t in SQL_TABLES if pascal_case(t) == type_name)
        columns = {camel_case(column.name): column for column in SQL_TABLES[table]}
        for prop_name, odl in properties.items():
            column = columns[prop_name]
            expected_type = (
                "text" if odl.type_name in PACK_MODEL.enums else SQL_TYPE_OF[odl.type_name]
            )
            assert column.sql_type == expected_type, f"{type_name}.{prop_name}"
            assert column.not_null == (odl.non_null or prop_name == "id"), (
                f"{type_name}.{prop_name}"
            )


def test_every_catalog_row_of_an_object_table_is_a_property_or_a_declared_link() -> None:
    for row in CATALOG:
        if row.object_type in NOT_OBJECT_TABLES:
            continue
        type_name = pascal_case(row.object_type)
        properties = PACK_MODEL.objects[type_name]
        if row.datatype.startswith("link:"):
            link = PACK_MODEL.links[row.datatype.removeprefix("link:")]
            assert link.source == type_name, f"{row.object_type}.{row.name}: link from-type"
        else:
            assert camel_case(row.name) in properties, f"{row.object_type}.{row.name}"


def test_every_catalog_table_column_has_exactly_one_row() -> None:
    for table, columns in SQL_TABLES.items():
        if table == "property":
            continue
        names = [column.name for column in columns]
        assert sorted(names) == sorted(CATALOG_BY_TABLE.get(table, {})), table


def test_every_link_is_backed_by_exactly_one_catalog_row() -> None:
    for link_name, link in PACK_MODEL.links.items():
        rows = [row for row in CATALOG if row.datatype == f"link:{link_name}"]
        assert len(rows) == 1, f"{link_name}: {len(rows)} catalog rows"
        if rows[0].object_type != "event_object":
            assert pascal_case(rows[0].object_type) == link.source, link_name


def test_the_touches_qualifier_is_the_event_object_qualifier() -> None:
    assert PACK_MODEL.links["Touches"].props["qualifier"] == OdlField("String", True, False)
    assert CATALOG_BY_TABLE["event_object"]["qualifier"] == "String"


def test_enum_values_match_the_sql_check_lists() -> None:
    for type_name, properties in PACK_MODEL.objects.items():
        table = next(t for t in SQL_TABLES if pascal_case(t) == type_name)
        for prop_name, odl in properties.items():
            if odl.type_name not in PACK_MODEL.enums:
                continue
            column = camel_case_to_column(table, prop_name)
            assert set(SQL_CHECKS[table][column]) == set(PACK_MODEL.enums[odl.type_name]), (
                f"{table}.{column}"
            )


def camel_case_to_column(table: str, prop_name: str) -> str:
    for column in SQL_TABLES[table]:
        if camel_case(column.name) == prop_name:
            return column.name
    raise AssertionError(f"{table}: no column for {prop_name}")


def test_every_object_type_has_ont_hash_and_a_unique_src_record_id() -> None:
    for type_name, properties in PACK_MODEL.objects.items():
        assert "ontHash" in properties, type_name
        assert properties["srcRecordId"].unique, type_name


def test_the_generated_provenance_yaml_is_a_fresh_export() -> None:
    committed = (PACK / "provenance.yaml").read_text(encoding="utf-8")
    assert committed == export_text(read_migrations())
    assert committed.splitlines()[0] == (
        "# Generated from infra/postgres/migrations/0006_ont.sql, "
        "0008_ont_catalog_bpi.sql, 0010_synth.sql. Do not edit."
    )
    assert f"version: {PACK_VERSION}" in committed


def test_the_pack_replays_the_catalog_migrations_in_file_order() -> None:
    # A new catalog migration must be added here on purpose: it changes the pack's classes.
    names = [migration.name for migration in read_migrations()]
    assert names == ["0006_ont.sql", "0008_ont_catalog_bpi.sql", "0010_synth.sql"]


def test_the_consent_exemptions_are_every_type_but_employee_and_email() -> None:
    expected = set(PACK_MODEL.objects) - PACK_ONLY_TABLE_TYPES
    assert _pack_yaml_consent() == expected
