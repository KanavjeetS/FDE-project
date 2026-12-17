"""Unit tests of the ont -> open-foundry mapping (Phase 2, tasks 2.16 and 2.17; spec U1-U10).

No database and no network. Fixture rows come from fixture.generate(); the route's rules come from
the same .odl files as bridge_fakes.FakeBulkApi.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest
from bridge_fakes import (
    FakeBulkApi,
    bulk_allowlist,
    load_schema,
)

from ct_dataplane.bridge.fixture import COLUMNS, FK_LINK_COLUMNS, generate, hashed_props
from ct_dataplane.bridge.mapping import (
    BRIDGED_OBJECT_TABLES,
    BRIDGED_OBJECT_TYPES,
    EXCLUDED,
    LINKS,
    REQUIRED_PROPERTIES,
    WRITE_BACK,
    MappingError,
    check_key,
    json_value,
    link_op,
    object_op,
    to_fga_type,
)
from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES, ont_hash
from ct_dataplane.bridge.provenance import MIGRATION, camel_case, parse_catalog, pascal_case

REPO_ROOT = Path(__file__).resolve().parents[2]
PROVENANCE = REPO_ROOT / "packs" / "p2p" / "provenance.yaml"
SECRET = "SECRET-NAME-123"  # noqa: S105 - a sentinel value that must never appear in a message


_fixture = cache(generate)  # the fixture is pure and seeded: build it once per session


def _fixture_rows(table: str) -> list[dict[str, object]]:
    rows = _fixture().rows[table]
    return [dict(zip(COLUMNS[table], row, strict=True)) for row in rows]


def _synthetic_row(table: str) -> dict[str, object]:
    """One valid row for a table the fixture leaves empty (email, exception, action)."""
    type_name = pascal_case(table)
    enums = load_schema().enums
    row: dict[str, object] = {column: None for column in COLUMNS[table]}
    prefix = {"email": "eml", "exception": "exc", "action": "act"}[table]
    row.update(
        {
            "id": f"{prefix}.fixture.000001",
            "_src_system": "fixture",
            "_src_record_id": "000001",
            "_load_id": "fixture-20261209",
            "_loaded_at": datetime(2026, 12, 9, tzinfo=UTC),
        }
    )
    if "org_id" in COLUMNS[table]:
        row["org_id"] = "org.ct.fixture"
    for name, datatype in OBJECT_PROPERTIES[type_name].items():
        column = next((c for c in COLUMNS[table] if camel_case(c) == name), None)
        if column is None or (column in row and row[column] is not None):
            continue
        if datatype.startswith("enum:"):
            row[column] = sorted(enums[datatype.removeprefix("enum:")])[0]
        else:
            row[column] = {
                "String": "x",
                "ID": "org.ct.fixture",
                "Boolean": False,
                "Int": 1,
                "Float": Decimal("1.00"),
                "DateTime": datetime(2026, 12, 9, tzinfo=UTC),
                "Date": date(2026, 1, 1),
            }[datatype]
    row["_ont_hash"] = ont_hash(type_name, hashed_props(table, row))
    return row


def _rehash(table: str, row: dict[str, object]) -> dict[str, object]:
    row["_ont_hash"] = ont_hash(pascal_case(table), hashed_props(table, row))
    return row


def _catalog_pairs() -> set[tuple[str, str, str]]:
    rows = parse_catalog(MIGRATION.read_text(encoding="utf-8"))
    return {
        (row.datatype.removeprefix("link:"), row.object_type, row.name)
        for row in rows
        if row.datatype.startswith("link:")
    }


def _provenance_properties() -> dict[str, dict[str, str]]:
    """type -> {property: column} from packs/p2p/provenance.yaml (generated, line format)."""
    result: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in PROVENANCE.read_text(encoding="utf-8").splitlines():
        header = re.match(r"^  (\w+):$", line)
        if header is not None:
            current = header.group(1)
            result[current] = {}
            continue
        entry = re.match(r"^      (\w+): \{column: (\w+), (?:datatype|class):", line)
        if entry is not None and current is not None:
            result[current][entry.group(1)] = entry.group(2)
    return result


# U1
@pytest.mark.parametrize(
    ("type_name", "expected"),
    [
        ("Organization", "organization"),
        ("LegalEntity", "legal_entity"),
        ("Supplier", "supplier"),
        ("Employee", "employee"),
        ("Material", "material"),
        ("PurchaseOrder", "purchase_order"),
        ("PoItem", "po_item"),
        ("PurchaseRequisition", "purchase_requisition"),
        ("GoodsReceipt", "goods_receipt"),
        ("Invoice", "invoice"),
        ("Payment", "payment"),
        ("Email", "email"),
        ("Exception", "exception"),
        ("Action", "action"),
        ("ProcessEvent", "process_event"),
        ("AuditRecord", "audit_record"),
        ("HTTPServer", "http_server"),
        ("ABC", "abc"),
    ],
)
def test_to_fga_type_follows_the_fork_rule(type_name: str, expected: str) -> None:
    assert to_fga_type(type_name) == expected


# U2
def test_json_value_converts_each_datatype() -> None:
    assert json_value("Float", Decimal("1250.10")) == 1250.1
    assert isinstance(json_value("Float", Decimal("1250.10")), float)
    assert (
        json_value("DateTime", datetime(2026, 12, 9, 1, tzinfo=UTC))
        == "2026-12-09T01:00:00.000000Z"
    )
    assert json_value("DateTime", datetime(2026, 12, 9, 1)) == "2026-12-09T01:00:00.000000Z"
    plus_one = timezone(timedelta(hours=1))
    assert json_value("DateTime", datetime(2026, 12, 9, 2, tzinfo=plus_one)) == (
        "2026-12-09T01:00:00.000000Z"
    )
    assert json_value("Date", date(2026, 12, 9)) == "2026-12-09"
    assert json_value("Boolean", True) is True
    assert json_value("Int", 7) == 7
    assert json_value("enum:InvoiceStatus", "PAID") == "PAID"
    assert json_value("String", "x") == "x"
    assert json_value("Float", None) is None


@pytest.mark.parametrize(
    ("datatype", "value"),
    [
        ("Int", True),
        ("Boolean", 1),
        ("Int", "7"),
        ("Float", True),
        ("Float", float("inf")),
        ("Float", "1250.10"),
        ("String", 5),
        ("String", "a\x00b"),
        ("DateTime", "2026-12-09"),
        ("Date", datetime(2026, 12, 9)),
        ("Unknown", 1),
    ],
)
def test_json_value_refuses_what_the_route_would_refuse(datatype: str, value: object) -> None:
    with pytest.raises(MappingError):
        json_value(datatype, value)


# U3
@pytest.mark.parametrize("table", BRIDGED_OBJECT_TABLES)
def test_object_op_passes_the_route_validator_with_the_odl_properties(table: str) -> None:
    type_name = pascal_case(table)
    rows = _fixture_rows(table)
    row = rows[0] if rows else _synthetic_row(table)
    op = object_op(type_name, row)
    assert op["op"] == "upsertObject"
    assert op["type"] == type_name
    assert op["id"] == row["id"]
    stored = set(load_schema().objects[type_name].props)
    assert set(op["properties"]) == stored  # type: ignore[arg-type]
    body = {"batchId": "b-u3", "compareProperty": "ontHash", "operations": [op]}
    response = FakeBulkApi().request(
        "POST",
        "https://gw.test/api/v1/bulk/upsert",
        {"Authorization": "Bearer TOKEN-1"},
        json.dumps(body).encode(),
        5.0,
    )
    assert response.status == 200, response.body


def test_every_fixture_type_is_covered_by_a_row_or_a_synthetic_one() -> None:
    for table in BRIDGED_OBJECT_TABLES:
        assert _fixture_rows(table) or _synthetic_row(table)


def test_required_properties_match_the_odl_bang_fields() -> None:
    pattern = re.compile(r"^\s+(\w+): \w+!")
    for table in BRIDGED_OBJECT_TABLES:
        type_name = pascal_case(table)
        text = (REPO_ROOT / "packs/p2p/schema" / f"{_odl_file(type_name)}").read_text(
            encoding="utf-8"
        )
        required = {m.group(1) for line in text.splitlines() if (m := pattern.match(line))}
        required.discard("id")
        assert REQUIRED_PROPERTIES[type_name] == frozenset(required), type_name


def _odl_file(type_name: str) -> str:
    for path in sorted((REPO_ROOT / "packs/p2p/schema").glob("*.odl")):
        if f"type {type_name} @objectType" in path.read_text(encoding="utf-8"):
            return path.name
    raise AssertionError(f"no .odl file defines {type_name}")


# U4
def test_a_changed_value_without_rehash_is_a_hash_mismatch_and_leaks_no_value() -> None:
    row = _fixture_rows("supplier")[0]
    row["name"] = SECRET
    with pytest.raises(MappingError) as caught:
        object_op("Supplier", row)
    assert caught.value.code == "HASH_MISMATCH"
    text = str(caught.value)
    assert "Supplier" in text and "HASH_MISMATCH" in text
    assert SECRET not in text


# U5
@pytest.mark.parametrize(
    "key",
    ["inv:fixture:000001", "inv.fixture.00#1", "inv.fixture." + "x" * 190, "inv.fixture.a b"],
)
def test_a_key_outside_the_route_pattern_is_refused(key: str) -> None:
    with pytest.raises(MappingError) as caught:
        check_key(key)
    assert caught.value.code == "INVALID_KEY"


def test_an_org_id_with_a_colon_is_refused_before_hashing() -> None:
    row = _fixture_rows("invoice")[0]
    row["org_id"] = "org:ct:fixture"
    with pytest.raises(MappingError) as caught:
        object_op("Invoice", row)
    assert caught.value.code == "INVALID_KEY"


def test_a_colon_key_in_an_object_row_is_refused() -> None:
    row = _fixture_rows("invoice")[0]
    row["id"] = "inv:fixture:999999"
    with pytest.raises(MappingError) as caught:
        object_op("Invoice", row)
    assert caught.value.code == "INVALID_KEY"


# U6
def test_a_null_required_property_is_refused_with_its_name() -> None:
    row = _fixture_rows("invoice")[0]
    row["amount_eur"] = None
    _rehash("invoice", row)
    with pytest.raises(MappingError) as caught:
        object_op("Invoice", row)
    assert caught.value.code == "REQUIRED"
    assert caught.value.field == "amountEur"


# U7
def test_bridged_types_match_the_compose_allowlist_and_exclusions_are_listed() -> None:
    names = [*BRIDGED_OBJECT_TYPES, *(link.name for link in LINKS)]
    assert len(BRIDGED_OBJECT_TYPES) == 14
    assert len(LINKS) == 21
    assert set(names) == bulk_allowlist()
    assert len(names) == len(set(names))
    assert set(EXCLUDED) == {"ProcessEvent", "AuditRecord", "PerformedBy", "Touches", "Records"}


# U8
def test_links_match_the_catalog_and_the_odl_endpoints() -> None:
    expected = {
        (name, table, column)
        for name, table, column in _catalog_pairs()
        if name not in {"Touches", "PerformedBy", "Records"}
    }
    assert {(link.name, link.table, link.column) for link in LINKS} == expected
    odl = load_schema().links
    for link in LINKS:
        assert odl[link.name].source == link.from_type, link.name
        assert odl[link.name].target == link.to_type, link.name
        assert link.from_type == pascal_case(link.table), link.name


def test_fk_columns_are_the_link_columns_of_the_fixture() -> None:
    for link in LINKS:
        assert link.column in FK_LINK_COLUMNS[link.table]


def test_link_op_carries_no_id_and_no_properties() -> None:
    link = next(item for item in LINKS if item.name == "BilledBy")
    op = link_op(link, "inv.fixture.000001", "sup.fixture.000002")
    assert op == {
        "op": "upsertLink",
        "linkType": "BilledBy",
        "from": "inv.fixture.000001",
        "to": "sup.fixture.000002",
        "replaceExisting": True,
    }


# U9
def test_every_bridged_property_maps_to_the_column_in_provenance_yaml() -> None:
    provenance = _provenance_properties()
    for table in BRIDGED_OBJECT_TABLES:
        type_name = pascal_case(table)
        assert type_name in provenance, type_name
        for column in COLUMNS[table]:
            if column in FK_LINK_COLUMNS.get(table, ()):
                continue
            name = camel_case(column)
            assert provenance[type_name].get(name) == column, (type_name, name)


# U10
def test_write_back_fields_exist_and_organization_has_no_org_id() -> None:
    for type_name, fields in WRITE_BACK.items():
        for field_name in fields:
            assert field_name in OBJECT_PROPERTIES[type_name]
    row = _fixture_rows("organization")[0]
    op = object_op("Organization", row)
    assert "orgId" not in op["properties"]  # type: ignore[operator]


def test_a_check_key_on_a_good_key_passes() -> None:
    check_key("inv.fixture.000001")
    check_key("sup.bpi.9")
    check_key("exc.r1.inv.bpi.123")
