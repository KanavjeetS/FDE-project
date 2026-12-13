"""Unit tests of the batcher (Phase 2, task 2.17; spec section 2.5, U11). Pure: no I/O."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from ct_dataplane.bridge.batcher import LINK_PHASE, OBJECT_PHASE, Batcher, new_run_id

ROUTE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,199}")
RUN = "br-20261213T101500Z-a1b2"


def _object(number: int) -> dict[str, object]:
    return {
        "op": "upsertObject",
        "type": "Invoice",
        "id": f"inv.fixture.{number:06d}",
        "properties": {"amountEur": float(number)},
    }


def _link(number: int) -> dict[str, object]:
    return {
        "op": "upsertLink",
        "linkType": "BilledBy",
        "from": f"inv.fixture.{number:06d}",
        "to": f"sup.fixture.{number:06d}",
    }


def _run(batcher: Batcher, ops: list[dict[str, object]]) -> list[object]:
    batches = []
    for op in ops:
        full = batcher.add(op)
        if full is not None:
            batches.append(full)
    last = batcher.flush()
    if last is not None:
        batches.append(last)
    return batches


def test_2500_objects_make_batches_of_1000_1000_500() -> None:
    batcher = Batcher(RUN, OBJECT_PHASE)
    batches = _run(batcher, [_object(n) for n in range(1, 2501)])
    assert [len(batch.ops) for batch in batches] == [1000, 1000, 500]  # type: ignore[attr-defined]


def test_a_byte_bound_of_2kb_splits_earlier_and_keeps_every_body_under_it() -> None:
    batcher = Batcher(RUN, OBJECT_PHASE, max_bytes=2048)
    batches = _run(batcher, [_object(n) for n in range(1, 301)])
    assert len(batches) > 3
    assert all(len(batch.body) <= 2048 for batch in batches)  # type: ignore[attr-defined]
    assert sum(len(batch.ops) for batch in batches) == 300  # type: ignore[attr-defined]


def test_batch_ids_are_unique_match_the_route_pattern_and_are_deterministic() -> None:
    first = _run(Batcher(RUN, OBJECT_PHASE, max_ops=7), [_object(n) for n in range(1, 30)])
    second = _run(Batcher(RUN, OBJECT_PHASE, max_ops=7), [_object(n) for n in range(1, 30)])
    ids = [batch.batch_id for batch in first]  # type: ignore[attr-defined]
    assert len(ids) == len(set(ids))
    assert all(ROUTE_ID.fullmatch(batch_id) for batch_id in ids)
    assert ids[0] == f"{RUN}.o0001"
    assert [batch.body for batch in first] == [batch.body for batch in second]  # type: ignore[attr-defined]


def test_object_batches_carry_compare_property_and_link_batches_do_not() -> None:
    objects = _run(Batcher(RUN, OBJECT_PHASE), [_object(1)])
    links = _run(Batcher(RUN, LINK_PHASE), [_link(1)])
    object_body = json.loads(objects[0].body)  # type: ignore[attr-defined]
    link_body = json.loads(links[0].body)  # type: ignore[attr-defined]
    assert object_body["compareProperty"] == "ontHash"
    assert object_body["batchId"] == f"{RUN}.o0001"
    assert set(object_body) == {"batchId", "compareProperty", "operations"}
    assert "compareProperty" not in link_body
    assert set(link_body) == {"batchId", "operations"}
    assert link_body["batchId"] == f"{RUN}.l0001"


def test_flush_on_an_empty_batcher_returns_none() -> None:
    batcher = Batcher(RUN, LINK_PHASE)
    assert batcher.flush() is None
    batcher.add(_link(1))
    assert batcher.flush() is not None
    assert batcher.flush() is None


def test_an_operation_of_the_other_phase_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        Batcher(RUN, OBJECT_PHASE).add(_link(1))
    with pytest.raises(ValueError):
        Batcher(RUN, LINK_PHASE).add(_object(1))


def test_a_duplicate_key_inside_one_batch_is_refused() -> None:
    batcher = Batcher(RUN, OBJECT_PHASE)
    batcher.add(_object(1))
    with pytest.raises(ValueError):
        batcher.add(_object(1))


def test_an_operation_larger_than_the_byte_bound_is_refused() -> None:
    with pytest.raises(ValueError):
        Batcher(RUN, OBJECT_PHASE, max_bytes=50).add(_object(1))


@pytest.mark.parametrize(("max_ops", "phase"), [(0, OBJECT_PHASE), (1001, OBJECT_PHASE), (5, "x")])
def test_bad_bounds_and_phases_are_refused(max_ops: int, phase: str) -> None:
    with pytest.raises(ValueError):
        Batcher(RUN, phase, max_ops=max_ops)


def test_new_run_id_has_the_route_safe_shape_and_the_utc_time() -> None:
    run_id = new_run_id(datetime(2026, 12, 13, 10, 15, 0, tzinfo=UTC))
    assert re.fullmatch(r"br-20261213T101500Z-[0-9a-f]{4}", run_id)
    assert ROUTE_ID.fullmatch(f"{run_id}.o0001")
