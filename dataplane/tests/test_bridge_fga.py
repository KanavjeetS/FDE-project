"""Unit tests of the org tuple sync (Phase 2, task 2.17; spec sections 1.5, 2.6, U18-U20).

No network: FakeOpenFga models one store, including OpenFGA 1.8.2's refusal of a chunk that holds
an existing tuple. The fake's Read pages are 100 tuples, as the bridge asks.
"""

from __future__ import annotations

import json
import random

import pytest
from bridge_fakes import FakeOpenFga, FakeSleep, error_response

from ct_dataplane.bridge.client import Response
from ct_dataplane.bridge.fga import FgaError, OrgTupleSync, TupleKey

STORE = "store-fixture"
ORG = "org.ct.fixture"
USER = f"organization:{ORG}"


def _key(object_id: str, fga_type: str = "invoice") -> TupleKey:
    return (USER, "org", f"{fga_type}:{object_id}")


def _sync(fake: FakeOpenFga, sleep: FakeSleep | None = None) -> OrgTupleSync:
    return OrgTupleSync(
        "https://openfga.test",
        STORE,
        fake,
        rng=random.Random(0),
        sleep=sleep or FakeSleep(),
    )


def _writes(fake: FakeOpenFga) -> list[dict[str, object]]:
    return [json.loads(call.body or b"{}") for call in fake.calls if call.url.endswith("/write")]


def _write_key_counts(fake: FakeOpenFga) -> list[int]:
    counts = []
    for payload in _writes(fake):
        section = payload.get("writes") or payload.get("deletes") or {}
        counts.append(len(section["tuple_keys"]))  # type: ignore[index,arg-type]
    return counts


# U18
def test_existing_follows_the_continuation_token_across_three_pages() -> None:
    fake = FakeOpenFga(STORE)
    fake.tuples = {_key(f"inv.fixture.{n:06d}") for n in range(1, 251)}
    found = _sync(fake).existing([ORG], ["invoice"])
    assert found == fake.tuples
    reads = [call for call in fake.calls if call.url.endswith("/read")]
    assert len(reads) == 3


def test_converge_writes_only_the_missing_keys_and_deletes_only_the_extras() -> None:
    fake = FakeOpenFga(STORE)
    existing = {_key(f"inv.fixture.{n:06d}") for n in range(1, 121)}
    fake.tuples = set(existing)
    desired = {_key(f"inv.fixture.{n:06d}") for n in range(61, 251)}
    written, deleted = _sync(fake).converge(desired, existing)
    assert (written, deleted) == (130, 60)
    assert fake.tuples == desired
    assert all(count <= 100 for count in _write_key_counts(fake))
    assert sorted(_write_key_counts(fake)) == [30, 60, 100]


def test_equal_sets_make_no_write_call() -> None:
    fake = FakeOpenFga(STORE)
    same = {_key(f"inv.fixture.{n:06d}") for n in range(1, 4)}
    fake.tuples = set(same)
    assert _sync(fake).converge(same, same) == (0, 0)
    assert _writes(fake) == []


def test_a_transient_read_failure_is_retried() -> None:
    fake = FakeOpenFga(STORE)
    fake.script = [error_response(503, "UNAVAILABLE", retryable=True)]
    sleep = FakeSleep()
    assert _sync(fake, sleep).existing([ORG], ["invoice"]) == set()
    assert len(sleep.delays) == 1


# U19
def test_a_chunk_rejected_for_an_existing_tuple_is_written_one_tuple_at_a_time() -> None:
    fake = FakeOpenFga(STORE)
    fake.tuples = {_key("inv.fixture.000001")}
    desired = {_key(f"inv.fixture.{n:06d}") for n in (1, 2, 3)}
    written, deleted = _sync(fake).converge(desired, set())
    assert (written, deleted) == (3, 0)
    assert fake.tuples == desired
    # one rejected chunk of 3, then three single writes
    assert _write_key_counts(fake) == [3, 1, 1, 1]


def test_a_missing_tuple_on_delete_counts_as_already_gone() -> None:
    fake = FakeOpenFga(STORE)
    gone = _key("inv.fixture.000009")
    fake.tuples = {_key("inv.fixture.000001")}
    written, deleted = _sync(fake).converge(set(), {gone})
    assert (written, deleted) == (0, 1)
    assert fake.tuples == {_key("inv.fixture.000001")}


def test_an_unexpected_400_is_an_error_and_nothing_is_retried() -> None:
    fake = FakeOpenFga(STORE)
    fake.script = [Response(400, {}, json.dumps({"code": "validation_error"}).encode())]
    with pytest.raises(FgaError):
        _sync(fake).converge({_key("inv.fixture.000001")}, set())
    assert len(_writes(fake)) == 1


# U20
@pytest.mark.parametrize(
    "bad",
    [
        ("user:alice", "org", "invoice:inv.fixture.000001"),
        (USER, "viewer", "invoice:inv.fixture.000001"),
        (USER, "org", "organization:org.ct.fixture"),
        (USER, "org", "ledger:inv.fixture.000001"),
    ],
)
def test_a_tuple_outside_the_org_relation_is_an_assertion_error_and_never_sent(
    bad: TupleKey,
) -> None:
    fake = FakeOpenFga(STORE)
    with pytest.raises(AssertionError):
        _sync(fake).converge({bad}, set())
    with pytest.raises(AssertionError):
        _sync(fake).converge(set(), {bad})
    assert [call for call in fake.calls if call.url.endswith("/write")] == []


def test_reading_the_organization_type_is_an_assertion_error() -> None:
    with pytest.raises(AssertionError):
        _sync(FakeOpenFga(STORE)).existing([ORG], ["organization"])


def test_the_write_body_names_the_store_and_the_org_relation_only() -> None:
    fake = FakeOpenFga(STORE)
    _sync(fake).converge({_key("inv.fixture.000001")}, set())
    call = next(c for c in fake.calls if c.url.endswith("/write"))
    assert call.url == f"https://openfga.test/stores/{STORE}/write"
    payload = json.loads(call.body or b"{}")
    assert payload["writes"]["tuple_keys"] == [
        {"user": USER, "relation": "org", "object": "invoice:inv.fixture.000001"}
    ]


def test_a_refused_read_is_an_error() -> None:
    fake = FakeOpenFga(STORE)
    fake.script = [Response(400, {}, json.dumps({"code": "validation_error"}).encode())]
    with pytest.raises(FgaError):
        _sync(fake).existing([ORG], ["invoice"])
