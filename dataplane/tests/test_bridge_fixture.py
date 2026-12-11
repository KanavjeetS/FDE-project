"""Unit tests of the seeded ontology fixture (Phase 2, task 2.11; DESIGN section 4; plan:199-215).

No database. The live load and the second-run checks are in tests/smoke/test_fixture_live.py.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from functools import cache

import pytest

from ct_dataplane.bridge.fixture import (
    COLUMNS,
    COUNTS,
    FK_LINK_COLUMNS,
    GATE_KEYS,
    LOAD_ID,
    OBJECT_TABLES,
    SEED,
    Fixture,
    fixture_hash,
    generate,
    hashed_props,
    keycloak_user_id,
)
from ct_dataplane.bridge.keys import KEY_RE
from ct_dataplane.bridge.ont_hash import ont_hash
from ct_dataplane.bridge.provenance import pascal_case

# Changed on 12 Dec 2026 for the dot-form keys (ADR-16 input), and again for po.fixture.000002
# requested_by_id = ct-approver (spec_2_13 O5). Only that one row's _ont_hash and value differ.
GOLDEN_FIXTURE_HASH = "30e847ab2db9be0a15d5b5a70449ce1a1463279182ebc4403d8baec5cb52724e"
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,199}$")  # the spec's id regex (section 1)
TABLE_PREFIX: dict[str, str] = {
    "organization": "org",
    "legal_entity": "le",
    "supplier": "sup",
    "employee": "emp",
    "material": "mat",
    "purchase_order": "po",
    "po_item": "poi",
    "purchase_requisition": "pr",
    "goods_receipt": "gr",
    "invoice": "inv",
    "payment": "pay",
    "email": "eml",
    "process_event": "evt",
    "exception": "exc",
    "action": "act",
    "audit_record": "aud",
}
# The table that each link column points at (the migration's REFERENCES clauses).
LINK_TARGET: dict[str, str] = {
    "parent_id": "legal_entity",
    "legal_entity_id": "legal_entity",
    "supplier_id": "supplier",
    "created_by_id": "employee",
    "approved_by_id": "employee",
    "performed_by_id": "employee",
    "purchase_order_id": "purchase_order",
    "po_item_id": "po_item",
    "material_id": "material",
    "invoice_id": "invoice",
    "exception_id": "exception",
    "action_key": "action",
}


@cache
def fixture() -> Fixture:
    return generate(SEED)


def _rows(table: str) -> list[dict[str, object]]:
    names = COLUMNS[table]
    return [dict(zip(names, row, strict=True)) for row in fixture().rows[table]]


def test_the_seed_and_load_id_are_the_plan_values() -> None:
    assert SEED == 20261209
    assert LOAD_ID == "fixture-20261209"


def test_row_counts_per_table_match_the_plan_and_the_addendum() -> None:
    for table, expected in COUNTS.items():
        assert len(fixture().rows[table]) == expected, table
    object_rows = sum(COUNTS[t] for t in COUNTS if t not in ("external_id", "event_object"))
    assert object_rows == 10_301  # plan 10,000 + Organization + 300 requisitions (addendum)
    assert COUNTS["external_id"] == 5_000  # one erpnext row per PO, Invoice and GR erp_name


def test_every_object_id_matches_the_table_check_and_the_id_regex() -> None:
    for table in COUNTS:
        if table in ("external_id", "event_object"):
            continue
        for row in _rows(table):
            key = str(row["id"])
            assert KEY_RE.fullmatch(key), (table, key)
            assert key.split(".", 1)[0] == TABLE_PREFIX[table], (table, key)
            assert ID_PATTERN.match(key), (table, key)
            assert len(key) <= 200


def test_every_fixture_key_is_dot_separated_with_no_colon_or_hash() -> None:
    """OpenFGA rejects ':' and '#' in object ids, so no key the fixture writes may contain them."""
    keys: list[str] = []
    for table in OBJECT_TABLES:
        for row in _rows(table):
            keys.append(str(row["id"]))
            for column in ("org_id", *FK_LINK_COLUMNS.get(table, ())):
                if row.get(column) is not None:
                    keys.append(str(row[column]))
    keys.extend(str(row["object_key"]) for row in _rows("external_id"))
    keys.extend(GATE_KEYS.values())
    assert len(keys) > 10_000
    for key in keys:
        assert KEY_RE.fullmatch(key), key
        assert ":" not in key and "#" not in key, key


def test_every_foreign_key_points_at_a_generated_key() -> None:
    object_tables = [t for t in COUNTS if t not in ("external_id", "event_object")]
    keys = {table: {row["id"] for row in _rows(table)} for table in object_tables}
    for table in object_tables:
        for row in _rows(table):
            link_columns = FK_LINK_COLUMNS[table]
            for column in link_columns:
                value = row[column]
                if value is None:
                    continue
                assert value in keys[LINK_TARGET[column]], f"{table}.{column} -> {value}"
    for row in _rows("invoice"):
        assert row["org_id"] == "org.ct.fixture"


def test_the_gate_scenarios_have_their_states() -> None:
    invoices = {row["id"]: row for row in _rows("invoice")}
    inv1 = invoices[GATE_KEYS["invoice_holdable"]]
    assert (inv1["status"], inv1["on_hold"], inv1["is_return"]) == ("SUBMITTED", False, False)
    assert inv1["amount_eur"] == Decimal("1250.00") == inv1["outstanding_eur"]
    assert inv1["erp_name"] == "ACC-PINV-2018-00042"
    inv2 = invoices[GATE_KEYS["invoice_paid"]]
    assert (inv2["status"], inv2["outstanding_eur"]) == ("PAID", Decimal("0.00"))
    inv3 = invoices[GATE_KEYS["invoice_held"]]
    assert (inv3["on_hold"], inv3["hold_comment"]) == (True, "Fixture hold: price check")
    assert inv3["amount_eur"] == Decimal("980.00")
    assert invoices[GATE_KEYS["invoice_held_over_10k"]]["amount_eur"] == Decimal("12500.00")
    assert invoices[GATE_KEYS["invoice_held_over_10k"]]["on_hold"] is True
    assert invoices[GATE_KEYS["invoice_over_10k"]]["amount_eur"] == Decimal("15000.00")
    assert invoices[GATE_KEYS["invoice_over_10k"]]["on_hold"] is False
    returned = invoices[GATE_KEYS["invoice_return"]]
    assert (returned["is_return"], returned["amount_eur"]) == (True, Decimal("-300.00"))
    assert invoices[GATE_KEYS["invoice_draft"]]["status"] == "DRAFT"
    suppliers = {row["id"]: row for row in _rows("supplier")}
    assert suppliers[GATE_KEYS["supplier_open"]]["blocked_for_invoices"] is False
    assert suppliers[GATE_KEYS["supplier_blocked"]]["blocked_for_invoices"] is True
    assert suppliers[GATE_KEYS["supplier_no_email"]]["contact_email"] is None
    assert suppliers[GATE_KEYS["supplier_open"]]["contact_email"] is not None
    orders = {row["id"]: row for row in _rows("purchase_order")}
    assert orders[GATE_KEYS["po_draft"]]["status"] == "DRAFT"
    assert orders[GATE_KEYS["po_draft"]]["grand_total_eur"] == Decimal("2400.00")
    assert orders[GATE_KEYS["po_pending_over_10k"]]["grand_total_eur"] == Decimal("12000.00")
    assert orders[GATE_KEYS["po_approved"]]["status"] == "APPROVED"
    assert orders[GATE_KEYS["po_approved"]]["approved_by_id"] is not None
    employees = {row["id"]: row for row in _rows("employee")}
    assert employees[GATE_KEYS["employee_gated"]]["is_system_actor"] is False
    assert GATE_KEYS["org"] == "org.ct.fixture"


def test_generation_is_deterministic_and_the_golden_hash_is_committed() -> None:
    assert generate(SEED) == generate(SEED)
    assert fixture_hash(generate(SEED)) == fixture_hash(fixture())
    assert fixture_hash(fixture()) == GOLDEN_FIXTURE_HASH


def test_the_fixture_hash_is_64_hex() -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", fixture_hash(fixture()))


def test_every_object_row_stores_the_ont_hash_of_its_properties() -> None:
    for table in COUNTS:
        if table in ("external_id", "event_object"):
            continue
        for row in _rows(table):
            props = hashed_props(table, row)
            assert row["_ont_hash"] == ont_hash(pascal_case(table), props), table


def test_requisitions_include_rejected_ones_without_an_order_item() -> None:
    rows = _rows("purchase_requisition")
    rejected = [row for row in rows if row["status"] == "REJECTED"]
    assert rejected
    assert all(row["po_item_id"] is None for row in rejected)


def test_one_purchase_order_has_two_or_more_requisitions() -> None:
    counts: dict[object, int] = {}
    for row in _rows("purchase_requisition"):
        if row["purchase_order_id"] is not None:
            counts[row["purchase_order_id"]] = counts.get(row["purchase_order_id"], 0) + 1
    assert max(counts.values()) >= 2


def test_every_invoice_has_a_due_date_and_some_payments_are_paid_after_it() -> None:
    invoices = {row["id"]: row for row in _rows("invoice")}
    assert all(isinstance(row["due_date"], date) for row in invoices.values())
    late = 0
    for payment in _rows("payment"):
        due = invoices[payment["invoice_id"]]["due_date"]
        assert isinstance(due, date)
        assert isinstance(payment["cleared_at"], datetime)
        late += payment["cleared_at"].date() > due
    assert late >= 3


def test_payments_are_one_per_paid_invoice() -> None:
    paid = {row["id"] for row in _rows("invoice") if row["status"] == "PAID"}
    assert {row["invoice_id"] for row in _rows("payment")} == paid
    assert len(paid) == 1200


def test_the_held_and_return_counts_are_the_plan_ones() -> None:
    submitted = [row for row in _rows("invoice") if row["status"] == "SUBMITTED"]
    assert len(submitted) == 700
    assert sum(1 for row in submitted if row["on_hold"]) == 35
    assert sum(1 for row in submitted if row["is_return"]) == 40
    for row in submitted:
        if row["is_return"]:
            assert row["amount_eur"] < 0 and row["outstanding_eur"] < 0  # type: ignore[operator]


def test_every_invoice_obeys_the_pack_rules() -> None:
    for row in _rows("invoice"):
        assert row["status"] != "PAID" or row["outstanding_eur"] == Decimal("0.00")
        assert not row["on_hold"] or row["hold_comment"] is not None


def test_every_lei_passes_the_iso_7064_mod_97_check() -> None:
    for row in _rows("legal_entity"):
        lei = str(row["lei"])
        assert re.fullmatch(r"^[A-Z0-9]{18}[0-9]{2}$", lei)
        # ISO 7064 mod 97-10: letters A=10..Z=35, and the whole 20-character number is 1 mod 97.
        assert int("".join(str(int(char, 36)) for char in lei)) % 97 == 1


def test_no_at_sign_outside_the_example_domain() -> None:
    for table in COUNTS:
        for row in _rows(table):
            for value in row.values():
                if isinstance(value, str) and "@" in value:
                    assert value.endswith(".example"), value


def test_every_business_date_falls_in_2018() -> None:
    for table in COUNTS:
        for row in _rows(table):
            for column, value in row.items():
                if column == "_loaded_at":  # the load stamp is the plan's 2026-12-09
                    continue
                if isinstance(value, datetime | date):
                    assert value.year == 2018, (table, column, value)


def test_money_has_two_decimals_and_risk_is_0_to_100() -> None:
    for row in _rows("supplier"):
        if row["risk_score"] is not None:
            assert Decimal("0") <= row["risk_score"] <= Decimal("100")  # type: ignore[operator]
    for row in _rows("po_item"):
        assert row["net_value_eur"].as_tuple().exponent == -2  # type: ignore[union-attr]


@pytest.mark.parametrize("table", ["supplier", "employee", "purchase_order"])
def test_the_table_is_not_empty(table: str) -> None:
    assert _rows(table)


def test_the_approver_requested_the_second_purchase_order_by_its_keycloak_id() -> None:
    """Segregation of duties (spec_2_13 O5): po 2 was requested by ct-approver, nobody else."""
    approver = keycloak_user_id("ct-approver")
    assert approver == "c7000000-0000-4000-8000-000000000005"
    orders = {row["id"]: row for row in _rows("purchase_order")}
    assert orders[GATE_KEYS["po_pending_over_10k"]]["requested_by_id"] == approver
    requested = {key for key, row in orders.items() if row["requested_by_id"] is not None}
    assert requested == {GATE_KEYS["po_pending_over_10k"]}


def test_the_material_and_requisition_gate_keys_have_their_states() -> None:
    assert GATE_KEYS["material"] == "mat.fixture.000001"
    materials = {row["id"] for row in _rows("material")}
    assert GATE_KEYS["material"] in materials
    requisitions = {row["id"]: row for row in _rows("purchase_requisition")}
    rejected = requisitions[GATE_KEYS["pr_rejected"]]
    assert (rejected["status"], rejected["po_item_id"]) == ("REJECTED", None)
    approved = requisitions[GATE_KEYS["pr_approved"]]
    assert approved["status"] == "APPROVED"
    assert approved["po_item_id"] is not None


def test_every_gate_key_names_a_generated_row() -> None:
    ids: set[object] = set()
    for table in OBJECT_TABLES:
        ids.update(row["id"] for row in _rows(table))
    for name, key in GATE_KEYS.items():
        assert key in ids, (name, key)


def test_the_gate_keys_are_dot_keys_only() -> None:
    for name, key in GATE_KEYS.items():
        assert KEY_RE.fullmatch(key) and ":" not in key, (name, key)


def test_the_fixture_reads_the_approver_id_from_the_users_file_only() -> None:
    assert keycloak_user_id("ct-approver") == "c7000000-0000-4000-8000-000000000005"
    with pytest.raises(ValueError, match="no test user"):
        keycloak_user_id("ct-nobody-such")
