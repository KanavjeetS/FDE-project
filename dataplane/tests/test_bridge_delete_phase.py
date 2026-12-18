"""Unit tests of the delete phase, the re-targets and the count parsing (Phase 3, task 3.16;
spec section 6.2 and 6.4; fork patch 4b).

The pure planners and the batcher are checked directly. The run-level tests use the offline rig of
test_bridge_run.py (FakeBulkApi with the delete operations, FakeOpenFga, FakeKeycloak).
"""

from __future__ import annotations

import io
import json
import random
from typing import Any

import pytest
from bridge_fakes import (
    ROUTE_PATH,
    FakeBulkApi,
    FakeKeycloak,
    FakeSleep,
    Router,
    error_response,
    json_response,
)
from test_bridge_run import Outcome, RefuseNth, Rig, cli, make_rig

from ct_dataplane.bridge.batcher import DELETE_PHASE, OBJECT_PHASE, Batch, Batcher, split_in_halves
from ct_dataplane.bridge.client import BulkClient, Response, TokenSource, _parse_result
from ct_dataplane.bridge.mapping import (
    LINKS,
    delete_link_op,
    delete_object_op,
    link_op,
)
from ct_dataplane.bridge.run import (
    NOT_CLEAN,
    OK,
    REFUSED,
    USAGE,
    BridgeFailure,
    Totals,
    _post,
    plan_link_deletes,
    plan_object_deletes,
)

RUN = "br-20261213T101500Z-a1b2"
LINK_BY_NAME = {spec.name: spec for spec in LINKS}
CASCADE = "CASCADE_LIMIT_EXCEEDED"
SECRET = "not-a-real-secret"  # noqa: S105 - a sentinel value that must never be printed
AUTH_ENDPOINT = "http://kc.test/auth/realms/openfoundry/protocol/openid-connect/token"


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


# -- CASCADE_LIMIT_EXCEEDED: a refused delete batch is split (pure, then through _post) ----------


def _delete_batch(count: int) -> Batch:
    batcher = Batcher(RUN, DELETE_PHASE, max_ops=1000)
    for number in range(count):
        batcher.add(delete_object_op("Invoice", f"inv.stale.{number:04d}"))
    batch = batcher.flush()
    assert batch is not None
    return batch


def _leaves(batch: Batch, depth: int) -> list[Batch]:
    if depth == 0:
        return [batch]
    return [leaf for half in split_in_halves(batch) for leaf in _leaves(half, depth - 1)]


def test_a_split_gives_two_ordered_halves_with_derived_ids() -> None:
    batch = _delete_batch(5)
    first, second = split_in_halves(batch)
    assert first.batch_id == f"{batch.batch_id}.a"
    assert second.batch_id == f"{batch.batch_id}.b"
    assert len(first.ops) == 2
    assert len(second.ops) == 3
    assert first.ops + second.ops == batch.ops
    assert json.loads(second.body) == {"batchId": second.batch_id, "operations": list(second.ops)}


def test_split_ids_are_deterministic_distinct_and_within_the_id_pattern() -> None:
    batch = _delete_batch(8)
    first_run = [leaf.batch_id for leaf in _leaves(batch, 3)]
    assert [leaf.batch_id for leaf in _leaves(batch, 3)] == first_run  # a rerun reuses the keys
    assert len(set(first_run)) == 8
    assert all(len(batch_id) <= 200 and "." in batch_id for batch_id in first_run)
    assert [op for leaf in _leaves(batch, 3) for op in leaf.ops] == list(batch.ops)


def test_a_batch_of_one_operation_is_not_split() -> None:
    with pytest.raises(ValueError):
        split_in_halves(_delete_batch(1))


class _BulkRoute:
    """A bulk route that refuses any batch of more than `limit` operations with `status` and `code`
    (nothing written) and accepts the rest. It records every batch id it was sent, and the
    operations of each batch it accepted."""

    def __init__(self, limit: int, status: int = 413, code: str = CASCADE) -> None:
        self._limit = limit
        self._status = status
        self._code = code
        self.posted: list[tuple[str, int]] = []
        self.accepted: list[tuple[str, list[Any]]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Response:
        payload = json.loads(body or b"{}")
        ops = payload["operations"]
        self.posted.append((payload["batchId"], len(ops)))
        if len(ops) > self._limit:
            return error_response(self._status, self._code)
        self.accepted.append((payload["batchId"], ops))
        counts = {"created": 0, "updated": 0, "unchanged": 0}
        return json_response(
            200,
            {
                "data": {
                    "objects": {**counts, "deleted": len(ops)},
                    "links": {**counts, "deleted": 0, "replaced": 0, "cascaded": 2 * len(ops)},
                    "tuples": {"minted": 0, "failed": 0},
                }
            },
        )


def _post_deletes(batch: Batch, route: _BulkRoute, err: io.StringIO) -> Totals:
    router = Router({"openid-connect": FakeKeycloak("ct-bridge", SECRET), ROUTE_PATH: route})
    tokens = TokenSource(AUTH_ENDPOINT, "ct-bridge", SECRET, router)
    client = BulkClient("http://api.test", tokens, router, rng=random.Random(0), sleep=FakeSleep())
    totals = Totals()
    _post(client, batch, totals, False, err, phase=DELETE_PHASE)
    return totals


def test_a_refused_delete_batch_is_split_until_each_piece_fits() -> None:
    route = _BulkRoute(limit=2)
    err = io.StringIO()
    batch = _delete_batch(5)
    totals = _post_deletes(batch, route, err)
    accepted_ids = [batch_id for batch_id, _ in route.accepted]
    assert len(set(accepted_ids)) == len(accepted_ids)
    assert all(batch_id.startswith(f"{batch.batch_id}.") for batch_id in accepted_ids)
    assert [op for _, ops in route.accepted for op in ops] == list(batch.ops)  # order kept
    assert (totals.deleted_objects, totals.cascaded, totals.sent_ops) == (5, 10, 5)
    assert err.getvalue().count("split after CASCADE_LIMIT_EXCEEDED") == 2
    assert "inv.stale" not in err.getvalue()  # no keys on the split lines


def test_a_single_operation_that_is_still_refused_is_a_refusal() -> None:
    route = _BulkRoute(limit=0)
    err = io.StringIO()
    with pytest.raises(BridgeFailure) as caught:
        _post_deletes(_delete_batch(2), route, err)
    assert caught.value.code == REFUSED
    assert route.posted == [(f"{RUN}.delete0001", 2), (f"{RUN}.delete0001.a", 1)]
    assert "refused: HTTP 413 CASCADE_LIMIT_EXCEEDED" in err.getvalue()
    assert "inv.stale" not in err.getvalue()


def test_any_other_refusal_in_the_delete_phase_is_not_split() -> None:
    route = _BulkRoute(limit=1, status=400, code="TYPE_NOT_ALLOWED")
    err = io.StringIO()
    with pytest.raises(BridgeFailure) as caught:
        _post_deletes(_delete_batch(4), route, err)
    assert caught.value.code == REFUSED
    assert route.posted == [(f"{RUN}.delete0001", 4)]
    assert "split" not in err.getvalue()


def test_a_cascade_refusal_outside_the_delete_phase_is_not_split() -> None:
    route = _BulkRoute(limit=1)
    err = io.StringIO()
    batcher = Batcher(RUN, OBJECT_PHASE, max_ops=10)
    for number in range(2):
        batcher.add(
            {"op": "upsertObject", "type": "Invoice", "id": f"inv.a.{number}", "properties": {}}
        )
    batch = batcher.flush()
    assert batch is not None
    router = Router({"openid-connect": FakeKeycloak("ct-bridge", SECRET), ROUTE_PATH: route})
    tokens = TokenSource(AUTH_ENDPOINT, "ct-bridge", SECRET, router)
    client = BulkClient("http://api.test", tokens, router, rng=random.Random(0), sleep=FakeSleep())
    with pytest.raises(BridgeFailure) as caught:
        _post(client, batch, Totals(), False, err, phase=OBJECT_PHASE)
    assert caught.value.code == REFUSED
    assert len(route.posted) == 1
    assert "split" not in err.getvalue()


class _CascadingApi(FakeBulkApi):
    """The route's CASCADE_LIMIT_EXCEEDED (api-spec.md): a batch whose deletes would cascade over
    `limit` links is refused with 413, and nothing is written."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self._limit = limit
        self.refusals = 0

    def _batch(self, payload: object) -> Response:
        ops = payload.get("operations") if isinstance(payload, dict) else None
        if isinstance(ops, list):
            doomed = {
                op.get("id")
                for op in ops
                if isinstance(op, dict) and op.get("op") == "deleteObject"
            }
            cascade = sum(
                1 for source, target in self.links.values() if source in doomed or target in doomed
            )
            if doomed and cascade > self._limit:
                self.refusals += 1
                return error_response(413, CASCADE)
        return super()._batch(payload)


def _cascading_rig(limit: int) -> tuple[Rig, _CascadingApi]:
    base = make_rig()
    api = _CascadingApi(limit)
    router = Router(
        {
            ROUTE_PATH: api,
            "openid-connect": base.keycloak,
            "/stores/store-fixture": base.openfga,
        }
    )
    return Rig(api, base.keycloak, base.openfga, base.ont, router), api


def _seed_stale_invoices(api: FakeBulkApi, count: int, links_each: int) -> None:
    for number in range(count):
        object_id = f"inv.stale.{number:04d}"
        api.seed_object("Invoice", object_id, {"ontHash": "x"})
        for link in range(links_each):
            api.links[("BilledBy", f"lk.stale.{number:04d}.{link}")] = (
                object_id,
                "sup.fixture.999999",
            )


def test_a_cascade_refusal_splits_the_delete_batch_and_the_run_completes() -> None:
    rig, api = _cascading_rig(limit=10)
    _seed_stale_invoices(api, count=6, links_each=3)  # one delete batch: 6 objects, 18 links
    result = cli(rig, "--no-slice")
    assert result.code in (OK, NOT_CLEAN)
    assert api.refusals == 1  # the whole batch; the two halves (9 links each) fit
    line = _line(result.out, "bridge deletes:")
    assert "objects=6" in line
    assert "cascaded=18" in line
    assert all(
        api.objects[("Invoice", f"inv.stale.{number:04d}")]["__deleted"] is True
        for number in range(6)
    )
    assert not any(source.startswith("inv.stale.") for source, _ in api.links.values())
    assert "split after CASCADE_LIMIT_EXCEEDED" in result.err
    assert "inv.stale" not in result.err


def test_a_delete_still_refused_at_one_operation_stops_the_run_as_before() -> None:
    rig, api = _cascading_rig(limit=1)
    _seed_stale_invoices(api, count=2, links_each=2)  # every piece cascades over 1 link
    result = cli(rig, "--no-slice")
    assert result.code == REFUSED
    assert api.refusals == 2  # the batch, then its first single-operation half, which stops the run
    assert "refused: HTTP 413 CASCADE_LIMIT_EXCEEDED" in result.err
    assert not any(obj.get("__deleted") for obj in api.objects.values())
    assert "inv.stale" not in result.err


def test_a_cascade_refusal_of_an_object_batch_stops_the_run_without_a_split() -> None:
    rig = make_rig()
    transport = RefuseNth(rig.router, 1, error_response(413, CASCADE))  # the first object batch
    result = cli(rig, "--no-slice", transport=transport)
    assert result.code == REFUSED
    assert len(transport.bodies) == 1
    assert "split" not in result.err
