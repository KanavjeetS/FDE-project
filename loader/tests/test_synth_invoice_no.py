"""Task 3.9, generator B3 (spec §2.4, §2.7): supplier invoice numbers (pure core, no database)."""

from __future__ import annotations

import itertools
import re
from datetime import UTC, datetime, timedelta

from ct_loader.synth.common import draw
from ct_loader.synth.invoice_no import (
    FORMATS,
    NAME,
    VERSION,
    InvoiceRef,
    assign_numbers,
    number_sequence,
    render,
    start_number,
)

SEED = "test-seed-b3"
SUPPLIER = "sup.bpi.S1"
T0 = datetime(2019, 1, 1, tzinfo=UTC)


def _ref(n: int, item: str, status: str = "SUBMITTED") -> InvoiceRef:
    return InvoiceRef(
        id=f"inv.bpi.{n:05d}",
        posted_at=T0 + timedelta(hours=n),
        po_item_id=item,
        status=status,
    )


def test_name_version_and_formats() -> None:
    assert NAME == "invoice_no"
    assert VERSION == "1"
    assert len(FORMATS) == 5


def test_start_number_is_in_range() -> None:
    for i in range(1_000):
        assert 1000 <= start_number(SEED, f"sup.bpi.{i}") < 91_000


def test_numbers_strictly_increase_with_posting_order() -> None:
    refs = [_ref(i, f"poi.bpi.{i}") for i in range(500)]
    _, numbers = assign_numbers(SUPPLIER, refs, SEED)
    ordered = [numbers[ref.id] for ref in refs]
    assert all(later > earlier for earlier, later in itertools.pairwise(ordered))


def test_each_invoice_consumes_one_to_three_numbers() -> None:
    refs = [_ref(i, f"poi.bpi.{i}") for i in range(200)]
    _, numbers = assign_numbers(SUPPLIER, refs, SEED)
    for earlier, later in itertools.pairwise(refs):
        expected = 1 + int(draw(SEED, NAME, VERSION, earlier.id) * 3)
        assert numbers[later.id] - numbers[earlier.id] == expected


def test_repost_reuses_the_cancelled_number_and_consumes_none() -> None:
    first = _ref(1, "poi.bpi.X", status="CANCELLED")
    repost = _ref(2, "poi.bpi.X")
    other = _ref(3, "poi.bpi.Y")
    _, numbers = assign_numbers(SUPPLIER, [first, repost, other], SEED)
    assert numbers[repost.id] == numbers[first.id]
    assert numbers[other.id] == numbers[first.id] + 1 + int(draw(SEED, NAME, VERSION, first.id) * 3)


def test_no_reuse_after_an_invoice_that_is_not_cancelled() -> None:
    first = _ref(1, "poi.bpi.X")
    second = _ref(2, "poi.bpi.X")
    _, numbers = assign_numbers(SUPPLIER, [first, second], SEED)
    assert numbers[second.id] > numbers[first.id]


def test_input_order_does_not_change_the_result() -> None:
    refs = [
        _ref(i, f"poi.bpi.{i % 7}", "CANCELLED" if i % 5 == 0 else "SUBMITTED") for i in range(60)
    ]
    assert assign_numbers(SUPPLIER, refs, SEED) == assign_numbers(SUPPLIER, refs[::-1], SEED)


def test_one_format_per_supplier() -> None:
    refs = [_ref(i, f"poi.bpi.{i}") for i in range(200)]
    rendered = number_sequence(SUPPLIER, refs, SEED)
    skeletons = {re.sub(r"\d+", "#", text) for text in rendered.values()}
    assert len(skeletons) == 1


def test_every_format_kind_is_used_across_suppliers() -> None:
    kinds: set[str] = set()
    for i in range(300):
        ref = _ref(i, "poi.bpi.x")
        text = number_sequence(f"sup.bpi.{i}", [ref], SEED)[ref.id]
        if text.startswith("INV-"):
            kinds.add("inv")
        elif text.startswith("RE"):
            kinds.add("re")
        elif text.startswith("F"):
            kinds.add("f")
        else:
            kinds.add("digits")
    assert kinds == {"inv", "re", "f", "digits"}


def test_render_uses_the_two_digit_year_of_the_posting() -> None:
    assert render("RE{yy}-{n:04d}", 7, datetime(2026, 12, 13, tzinfo=UTC)) == "RE26-0007"
    assert render("{yy}{n:05d}", 1, datetime(2009, 6, 1, tzinfo=UTC)) == "0900001"
    assert render("INV-{n:06d}", 123, datetime(2019, 1, 1, tzinfo=UTC)) == "INV-000123"
