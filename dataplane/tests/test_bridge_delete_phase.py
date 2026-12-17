"""Unit tests of the delete phase, the re-targets and the count parsing (Phase 3, task 3.16;
spec section 6.2 and 6.4; fork patch 4b).

The pure planners and the batcher are checked directly. The run-level tests use the offline rig of
test_bridge_run.py (FakeBulkApi with the delete operations, FakeOpenFga, FakeKeycloak).
"""

from __future__ import annotations

import json

import pytest
from test_bridge_run import Outcome, cli, make_rig

from ct_dataplane.bridge.batcher import DELETE_PHASE, Batcher
from ct_dataplane.bridge.client import Response, _parse_result
from ct_dataplane.bridge.mapping import (
    LINKS,
    delete_link_op,
    delete_object_op,
    link_op,
)
from ct_dataplane.bridge.run import (
    NOT_CLEAN,
    OK,
    USAGE,
    BridgeFailure,
    plan_link_deletes,
    plan_object_deletes,
)

RUN = "br-20261213T101500Z-a1b2"
LINK_BY_NAME = {spec.name: spec for spec in LINKS}


# -- planners (pure) --------------------------------------------------------------------------


def test_stale_objects_are_deleted_sorted_and_the_slice_ones_are_kept() -> None:
    live = {"a": {"deleted": False}, "b": {"deleted": False}, "c": {"deleted": False}}
    assert plan_object_deletes("Invoice", live, {"a"}, allow_mass=False) == ["b", "c"]


def test_soft_deleted_rows_are_not_deleted_again() -> None:
    live = {"a": {"deleted": False}, "b": {"deleted": True}}
    assert plan_object_deletes("Invoice", live, {"a"}, allow_mass=False) == []


def test_a_live_pair_whose_source_stays_in_the_slice_but_left_ont_is_deleted_once() -> None:
    live = {
        ("inv.fixture.1", "sup.fixture.1"),
        ("inv.fixture.2", "sup.fixture.2"),
        ("inv.fixture.9", "sup.fixture.9"),
    }
    sent = {("inv.fixture.2", "sup.fixture.2")}
    ops = plan_link_deletes("BilledBy", live, sent, from_ids={"inv.fixture.1", "inv.fixture.2"})
    assert ops == [delete_link_op(LINK_BY_NAME["BilledBy"], "inv.fixture.1", "sup.fixture.1")]


def test_a_foundry_equal_to_the_slice_gives_no_operation() -> None:
    pair = {("inv.fixture.1", "sup.fixture.1")}
    assert plan_link_deletes("BilledBy", pair, pair, {"inv.fixture.1"}) == []
    live = {"a": {"deleted": False}}
    assert plan_object_deletes("Invoice", live, {"a"}, allow_mass=False) == []


def test_the_mass_delete_guard_refuses_more_than_half_of_a_large_type() -> None:
    live = {f"inv.{n:04d}": {"deleted": False} for n in range(200)}
    slice_ids = {f"inv.{n:04d}" for n in range(50)}
    with pytest.raises(BridgeFailure) as caught:
        plan_object_deletes("Invoice", live, slice_ids, allow_mass=False)
    assert caught.value.code == USAGE
    assert "--allow-mass-delete" in caught.value.message


def test_the_mass_delete_guard_lets_the_flag_through() -> None:
    live = {f"inv.{n:04d}": {"deleted": False} for n in range(200)}
    slice_ids = {f"inv.{n:04d}" for n in range(50)}
    assert len(plan_object_deletes("Invoice", live, slice_ids, allow_mass=True)) == 150


def test_the_guard_needs_more_than_a_hundred_rows() -> None:
    live = {f"inv.{n:03d}": {"deleted": False} for n in range(20)}
    assert len(plan_object_deletes("Invoice", live, set(), allow_mass=False)) == 20


# -- mapping ----------------------------------------------------------------------------------


def test_requisition_for_has_no_replace_and_invoice_for_does() -> None:
    requisition = link_op(LINK_BY_NAME["RequisitionFor"], "pr.fixture.1", "poi.fixture.1")
    invoice = link_op(LINK_BY_NAME["InvoiceFor"], "inv.fixture.1", "poi.fixture.1")
    assert "replaceExisting" not in requisition
    assert invoice["replaceExisting"] is True


def test_delete_operations_have_the_fork_wire_shape() -> None:
    assert delete_object_op("Invoice", "inv.fixture.1") == {
        "op": "deleteObject",
        "type": "Invoice",
        "id": "inv.fixture.1",
    }
    assert delete_link_op(LINK_BY_NAME["BilledBy"], "inv.fixture.1", "sup.fixture.1") == {
        "op": "deleteLink",
        "linkType": "BilledBy",
        "from": "inv.fixture.1",
        "to": "sup.fixture.1",
    }


# -- batcher ----------------------------------------------------------------------------------


def test_the_delete_phase_takes_deletes_and_refuses_upserts() -> None:
    batcher = Batcher(RUN, DELETE_PHASE, max_ops=10)
    assert batcher.add(delete_object_op("Invoice", "inv.fixture.1")) is None
    with pytest.raises(ValueError):
        batcher.add({"op": "upsertLink", "linkType": "BilledBy", "from": "a", "to": "b"})
    batch = batcher.flush()
    assert batch is not None
    assert batch.batch_id == f"{RUN}.delete0001"
    body = json.loads(batch.body)
    assert "compareProperty" not in body


def test_a_repeated_key_in_one_delete_batch_is_refused() -> None:
    batcher = Batcher(RUN, DELETE_PHASE, max_ops=10)
    batcher.add(delete_object_op("Invoice", "inv.fixture.1"))
    batcher.add(delete_link_op(LINK_BY_NAME["BilledBy"], "inv.fixture.1", "sup.fixture.1"))
    with pytest.raises(ValueError):
        batcher.add(delete_object_op("Invoice", "inv.fixture.1"))


# -- client -----------------------------------------------------------------------------------


def test_the_client_reads_the_new_counts_and_treats_absent_ones_as_zero() -> None:
    body = {
        "data": {
            "objects": {"created": 0, "updated": 0, "unchanged": 0, "deleted": 2},
            "links": {
                "created": 1,
                "updated": 0,
                "unchanged": 0,
                "deleted": 3,
                "replaced": 4,
                "cascaded": 5,
            },
        }
    }
    result = _parse_result(Response(200, {}, json.dumps(body).encode()), attempts=1)
    assert result.objects.deleted == 2
    assert (result.links.deleted, result.links.replaced, result.links.cascaded) == (3, 4, 5)


def test_absent_new_counts_are_zero() -> None:
    body = {
        "data": {
            "objects": {"created": 1, "updated": 0, "unchanged": 0},
            "links": {"created": 0, "updated": 0, "unchanged": 0},
        }
    }
    result = _parse_result(Response(200, {}, json.dumps(body).encode()), attempts=1)
    assert result.objects.deleted == 0
    assert result.links.replaced == 0
    assert result.links.cascaded == 0


# -- run level (offline rig) ------------------------------------------------------------------


def _line(out: str, prefix: str) -> str:
    matches = [line for line in out.splitlines() if line.startswith(prefix)]
    assert matches, f"no line starting {prefix!r} in the output"
    return matches[0]


def test_a_stale_invoice_is_soft_deleted_and_counted() -> None:
    rig = make_rig()
    rig.api.seed_object("Invoice", "inv.stale.1", {"ontHash": "x"})
    result: Outcome = cli(rig, "--no-slice")
    assert result.code in (OK, NOT_CLEAN)
    assert "bridge deletes: objects=1 links=0" in result.out
    assert rig.api.objects[("Invoice", "inv.stale.1")]["__deleted"] is True


def test_a_second_run_deletes_nothing() -> None:
    rig = make_rig()
    rig.api.seed_object("Invoice", "inv.stale.1", {"ontHash": "x"})
    cli(rig, "--no-slice")
    result = cli(rig, "--no-slice")
    assert "bridge deletes: objects=0 links=0" in result.out


def test_a_stale_link_of_a_surviving_invoice_is_replaced_not_left_behind() -> None:
    # The invoice stays in ont and its BilledBy is many-to-one: the upsert with replaceExisting
    # replaces the old link (counted as replaced), so no deleteLink is needed for it.
    rig = make_rig()
    rig.api.links[("BilledBy", "lk.stale.1")] = ("inv.fixture.000001", "sup.fixture.999999")
    result = cli(rig, "--no-slice")
    assert "replaced=1" in _line(result.out, "bridge deletes:")
    assert ("BilledBy", "lk.stale.1") not in rig.api.links


def test_a_large_stale_set_is_refused_without_the_flag_and_sends_nothing() -> None:
    rig = make_rig()
    count = len(rig.ont.tables["invoice"]) + 101
    for index in range(count):
        rig.api.seed_object("Invoice", f"inv.stale.{index:04d}", {"ontHash": "x"})
    result = cli(rig, "--no-slice")
    assert result.code == USAGE
    assert "--allow-mass-delete" in result.err
    assert not any(obj.get("__deleted") for obj in rig.api.objects.values())


def test_a_large_stale_set_runs_with_the_flag() -> None:
    rig = make_rig()
    count = len(rig.ont.tables["invoice"]) + 101
    for index in range(count):
        rig.api.seed_object("Invoice", f"inv.stale.{index:04d}", {"ontHash": "x"})
    result = cli(rig, "--no-slice", "--allow-mass-delete")
    assert f"bridge deletes: objects={count}" in result.out
