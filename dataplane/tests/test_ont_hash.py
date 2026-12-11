"""The ontology content hash (Phase 2, task 2.11; plan:192; DESIGN section 4).

ont_hash(type_name, props) is the _ont_hash the fixture writes and the bridge recomputes. These
tests pin the canonical form: key order, NULL, Float as a 2-decimal string, DateTime as UTC with
Z, Date, Boolean and Int, the excluded keys, and a golden vector whose expected value is computed
from the canonical JSON literal below with hashlib alone, not from the function under test.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from ct_dataplane.bridge.ont_hash import OBJECT_PROPERTIES, canonical_json, ont_hash

# The canonical JSON of the Invoice below, written out by hand (sorted keys, no spaces).
INVOICE_CANONICAL = (
    '{"amountEur":"1250.00","dueDate":"2018-03-31","erpName":"ACC-PINV-2018-00042",'
    '"holdComment":null,"id":"inv.fixture.000001","isReturn":false,"onHold":false,'
    '"orgId":"org.ct.fixture","outstandingEur":"1250.00","postedAt":"2018-03-01T08:00:00.000000Z",'
    '"srcRecordId":"000001","srcSystem":"fixture","status":"SUBMITTED",'
    '"supplierInvoiceNo":"SI-000001"}'
)
# Changed on 12 Dec 2026 only because the id format changed (colon keys to dot keys, ADR-16 input).
GOLDEN_INVOICE_HASH = "b8488e8f61b4759c155c8b10c8796327f40cefdffe15bb873df08317860cc040"

INVOICE_PROPS: dict[str, object] = {
    "id": "inv.fixture.000001",
    "srcSystem": "fixture",
    "srcRecordId": "000001",
    "orgId": "org.ct.fixture",
    "erpName": "ACC-PINV-2018-00042",
    "supplierInvoiceNo": "SI-000001",
    "amountEur": Decimal("1250.00"),
    "outstandingEur": Decimal("1250.00"),
    "status": "SUBMITTED",
    "isReturn": False,
    "onHold": False,
    "holdComment": None,
    "postedAt": "2018-03-01T10:00:00+02:00",
    "dueDate": "2018-03-31",
}


def _invoice(**changes: object) -> dict[str, object]:
    return {**INVOICE_PROPS, **changes}


def test_the_golden_vector_matches_the_hand_written_canonical_form() -> None:
    assert canonical_json("Invoice", INVOICE_PROPS) == INVOICE_CANONICAL


def test_the_golden_vector_hash_is_the_sha256_of_the_canonical_form() -> None:
    expected = hashlib.sha256(INVOICE_CANONICAL.encode("utf-8")).hexdigest()
    assert expected == GOLDEN_INVOICE_HASH
    assert ont_hash("Invoice", INVOICE_PROPS) == GOLDEN_INVOICE_HASH


def test_the_hash_is_64_lowercase_hex() -> None:
    assert re.fullmatch(r"[0-9a-f]{64}", ont_hash("Invoice", INVOICE_PROPS))


def test_key_order_does_not_change_the_hash() -> None:
    reordered = dict(reversed(list(INVOICE_PROPS.items())))
    assert ont_hash("Invoice", reordered) == GOLDEN_INVOICE_HASH


def test_a_null_is_written_as_json_null_with_its_key_present() -> None:
    canonical = canonical_json("Invoice", _invoice(holdComment=None))
    assert '"holdComment":null' in canonical


def test_a_missing_property_is_an_error_not_a_silent_null() -> None:
    props = {key: value for key, value in INVOICE_PROPS.items() if key != "holdComment"}
    with pytest.raises(ValueError, match="holdComment"):
        ont_hash("Invoice", props)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("1.5"), "1.50"),
        (Decimal("1250"), "1250.00"),
        (Decimal("-0.5"), "-0.50"),
        (Decimal("0.125"), "0.12"),
        (1.5, "1.50"),
    ],
)
def test_a_float_is_a_two_decimal_string(value: object, expected: str) -> None:
    canonical = canonical_json("Invoice", _invoice(amountEur=value))
    assert f'"amountEur":"{expected}"' in canonical


def test_a_datetime_with_an_offset_is_written_in_utc_with_z() -> None:
    canonical = canonical_json("Invoice", _invoice(postedAt="2026-01-01T10:00:00+02:00"))
    assert '"postedAt":"2026-01-01T08:00:00.000000Z"' in canonical


def test_a_datetime_already_in_utc_keeps_its_microseconds() -> None:
    canonical = canonical_json(
        "Invoice", _invoice(postedAt=datetime(2018, 1, 2, 3, 4, 5, 6000, tzinfo=UTC))
    )
    assert '"postedAt":"2018-01-02T03:04:05.006000Z"' in canonical


def test_a_naive_datetime_is_taken_as_utc() -> None:
    canonical = canonical_json("Invoice", _invoice(postedAt=datetime(2018, 1, 2, 3, 4, 5)))
    assert '"postedAt":"2018-01-02T03:04:05.000000Z"' in canonical


def test_a_date_is_iso_yyyy_mm_dd() -> None:
    canonical = canonical_json("Invoice", _invoice(dueDate=date(2018, 3, 31)))
    assert '"dueDate":"2018-03-31"' in canonical


def test_an_int_is_a_json_integer_not_a_string() -> None:
    canonical = canonical_json(
        "PoItem",
        {
            "id": "poi.fixture.000001",
            "srcSystem": "fixture",
            "srcRecordId": "000001",
            "orgId": "org.ct.fixture",
            "flowType": "TWO_WAY",
            "spendArea": None,
            "netValueEur": Decimal("10"),
            "quantity": 3,
            "unitPriceEur": None,
            "promisedDate": None,
        },
    )
    assert '"quantity":3' in canonical
    assert json.loads(canonical)["quantity"] == 3
    assert canonical_json("Invoice", _invoice(isReturn=True)).count('"isReturn":true') == 1


def test_the_loader_bookkeeping_keys_are_not_hashed() -> None:
    with_bookkeeping = _invoice(
        loadId="fixture-20261209",
        loadedAt="2026-12-09T00:00:00Z",
        ontHash="f" * 64,
    )
    assert ont_hash("Invoice", with_bookkeeping) == GOLDEN_INVOICE_HASH


def test_changing_a_property_changes_the_hash() -> None:
    assert ont_hash("Invoice", _invoice(status="PAID", outstandingEur=Decimal("0"))) != (
        GOLDEN_INVOICE_HASH
    )


def test_an_unknown_property_is_an_error() -> None:
    with pytest.raises(ValueError, match="notAProperty"):
        ont_hash("Invoice", _invoice(notAProperty="x"))


def test_an_unknown_type_is_an_error() -> None:
    with pytest.raises(ValueError, match="NoSuchType"):
        ont_hash("NoSuchType", INVOICE_PROPS)


def test_a_float_that_is_not_a_number_is_an_error() -> None:
    with pytest.raises((ValueError, ArithmeticError)):
        ont_hash("Invoice", _invoice(amountEur="not a number"))


def test_every_object_type_in_the_table_has_id_and_src_keys() -> None:
    assert "Organization" in OBJECT_PROPERTIES
    for type_name, properties in OBJECT_PROPERTIES.items():
        assert {"id", "srcSystem", "srcRecordId"} <= set(properties), type_name
        if type_name != "Organization":
            assert "orgId" in properties, type_name
