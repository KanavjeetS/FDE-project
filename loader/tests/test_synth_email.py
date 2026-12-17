"""Email generator B8 (Phase 3, task 3.9; spec §2.4 row B8, §2.7). Pure cores only.

The SQL writes are exercised by tests/smoke/test_synth_live.py (task C1).
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from itertools import pairwise

import pytest

from ct_dataplane.bridge.keys import KEY_RE
from ct_loader.synth import email
from ct_loader.synth.common import SynthError

SEED = "20261213"
CONTACT = re.compile(r"^ap\.[a-z0-9-]+@[a-z0-9-]+\.example$")
EML_ID = re.compile(r"^eml\.[a-z0-9]+\.[a-f0-9]{32}$")
MESSAGE_ID = re.compile(r"^<[0-9a-f]{16}@ct\.example>$")


def _pos(count_suppliers: int, per_supplier: int = 2) -> dict[str, list[email.PoRef]]:
    pos: dict[str, list[email.PoRef]] = {}
    for s in range(count_suppliers):
        supplier = f"sup.bpi.V{s:04d}"
        pos[supplier] = [
            email.PoRef(
                id=f"po.bpi.V{s:04d}.{p}",
                document_no=f"45{s:04d}{p:03d}",
                order_date=date(2018, 3, 1 + p),
                supplier_id=supplier,
            )
            for p in range(per_supplier)
        ]
    return pos


def test_a_slug_is_lowercase_hyphenated_and_the_contact_address_is_rfc_2606() -> None:
    assert email.slugify("V 1234/AB") == "v-1234-ab"
    address = email.contact_email("V 1234/AB")
    assert address == "ap.v-1234-ab@v-1234-ab.example"
    assert CONTACT.fullmatch(address)


def test_a_vendor_code_with_no_letters_or_digits_is_refused() -> None:
    with pytest.raises(SynthError, match="vendor code"):
        email.slugify("!!!")


def test_every_message_has_a_contract_shaped_id_and_message_id() -> None:
    messages = email.build_messages(SEED, _pos(8))
    assert messages
    for message in messages:
        assert KEY_RE.fullmatch(message.key)
        assert EML_ID.fullmatch(message.key), message.key
        assert MESSAGE_ID.fullmatch(message.message_id), message.message_id
    assert len({m.key for m in messages}) == len(messages)


def test_replies_are_prefixed_and_the_first_message_is_not() -> None:
    messages = email.build_messages(SEED, _pos(8))
    threads: dict[tuple[str, int], list[email.Message]] = {}
    for message in messages:
        threads.setdefault((message.supplier_id, message.thread), []).append(message)
    for thread in threads.values():
        thread.sort(key=lambda m: m.index)
        assert not thread[0].subject.startswith("Re: ")
        for reply in thread[1:]:
            assert reply.subject == "Re: " + thread[0].subject
    subjects = {m.subject.removeprefix("Re: ") for m in messages}
    for subject in subjects:
        assert subject.startswith("PO 45")
        assert subject.endswith(
            ("order confirmation", "delivery date", "invoice query", "price update")
        )


def test_direction_alternates_from_outbound_sent_to_inbound_received() -> None:
    messages = email.build_messages(SEED, _pos(8))
    for message in messages:
        if message.index % 2 == 0:
            assert (message.direction, message.status) == ("OUTBOUND", "SENT")
        else:
            assert (message.direction, message.status) == ("INBOUND", "RECEIVED")


def test_sent_times_start_at_the_order_day_and_increase_inside_a_thread() -> None:
    pos = _pos(6)
    order_day = {p.id: p.order_date for ps in pos.values() for p in ps}
    messages = email.build_messages(SEED, pos)
    by_thread: dict[tuple[str, int], list[email.Message]] = {}
    for message in messages:
        by_thread.setdefault((message.supplier_id, message.thread), []).append(message)
    for thread in by_thread.values():
        thread.sort(key=lambda m: m.index)
        first_day = order_day[thread[0].po_id]
        start = datetime(first_day.year, first_day.month, first_day.day, 9, tzinfo=UTC)
        assert thread[0].sent_at >= start
        assert all(later.sent_at > earlier.sent_at for earlier, later in pairwise(thread))


def test_only_three_hundred_suppliers_get_threads_and_each_has_one_to_three() -> None:
    messages = email.build_messages(SEED, _pos(350))
    suppliers = {m.supplier_id for m in messages}
    assert len(suppliers) == email.SAMPLE_SUPPLIERS == 300
    threads_per: dict[str, set[int]] = {}
    for message in messages:
        threads_per.setdefault(message.supplier_id, set()).add(message.thread)
    assert all(1 <= len(threads) <= 3 for threads in threads_per.values())


def test_the_thread_purchase_order_is_one_of_the_suppliers_own() -> None:
    pos = _pos(10)
    messages = email.build_messages(SEED, pos)
    for message in messages:
        own = {p.id for p in pos[message.supplier_id]}
        assert message.po_id in own


def test_the_output_is_deterministic_and_does_not_depend_on_input_order() -> None:
    pos = _pos(12)
    reordered = {k: list(reversed(v)) for k, v in reversed(list(pos.items()))}
    assert email.build_messages(SEED, pos) == email.build_messages(SEED, reordered)
    assert email.build_messages(SEED, pos) != email.build_messages("7", pos)


def test_a_supplier_without_purchase_orders_is_not_threaded() -> None:
    one_po = {"sup.bpi.N": [email.PoRef("po.bpi.N.1", "4500000001", date(2018, 1, 2), "sup.bpi.N")]}
    assert email.build_messages(SEED, one_po)
    assert email.build_messages(SEED, {"sup.bpi.N": []}) == []
