"""Gate 3, G3.1 to G3.8: the data pipeline on the live core database (task 3.22).

Read only: every query runs on the read-only session of the `owner` fixture. Each docstring quotes
the "passes when" text of docs/phases/PHASE_3_PLAN.md. Where a recorded decision changed a number
(ADR-17, PHASE_3_MEASUREMENTS.md, PHASE_3_SPEC_LOADER.md), the test asserts the recorded number and
says so. Counts are taken on the BPI rows (`_src_system = 'bpi'`) and, for events, without the rows
the planter inserted after build-ont (trainer.planted_value, op 'insert'; ADR-17 item 3).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from gate3_support import (
    NON_OBJECT_TABLES,
    REPO,
    Conn,
    one,
    planted_insert_filter,
    planted_touched_filter,
    planted_touched_source_filter,
    provenance_triples,
    rows,
)

from ct_loader import crosscheck, sim_p2p
from ct_loader.synth.gleif import iter_records
from ct_loader.synth.lei import lei_valid
from ct_loader.synth.run import SYNTH_COLUMNS

BPI_EVENTS = 1_595_923
BPI_CASES = 251_734
BPI_ORDERS = 76_349


# --- G3.1 ------------------------------------------------------------------------------------


def test_g3_1_staged_bpi_counts(owner: Conn) -> None:
    """G3.1 passes when: "`stg.bpi_event` = 1,595,923 rows; distinct cases = 251,734; distinct
    `(Company, Purchasing Document)` = 76,349"."""
    assert one(owner, "SELECT count(*) FROM stg.bpi_event") == BPI_EVENTS
    assert one(owner, "SELECT count(DISTINCT case_id) FROM stg.bpi_event") == BPI_CASES
    assert one(owner, "SELECT count(*) FROM stg.bpi_case") == BPI_CASES
    assert (
        one(owner, "SELECT count(DISTINCT (company, purchasing_document)) FROM stg.bpi_case")
        == BPI_ORDERS
    )


# --- G3.2 ------------------------------------------------------------------------------------


def test_g3_2_ocel_crosscheck(owner: Conn) -> None:
    """G3.2 passes when: "Event count and per-activity counts of `BPIC19.jsonocel` equal the XES;
    every OCEL item object maps to one XES case; differences listed in the DQ report (target 0
    unexplained)". Recomputed live from stg.bpi_event and stg.ocel_event; the OCEL file has 330,685
    objects of which 251,734 are items (PHASE_3_MEASUREMENTS.md section 2)."""
    report = crosscheck.run_checks(owner)
    assert report["xes_events"] == BPI_EVENTS
    assert report["ocel_events"] == BPI_EVENTS
    assert report["xes_cases"] == BPI_CASES
    assert report["ocel_item_objects"] == BPI_CASES
    assert report["differences"] == []
    assert report["unexplained"] == 0
    assert one(owner, "SELECT count(*) FROM stg.ocel_object") == 330_685


# --- G3.3 ------------------------------------------------------------------------------------


def test_g3_3_ontology_holds_full_bpi(owner: Conn) -> None:
    """G3.3 passes when: "`ont.process_event` = 1,595,923; `ont.po_item` = 251,734;
    `ont.purchase_order` = 76,349; `ont.employee` = distinct BPI users (627 expected, 20 `batch_*`
    with `is_system_actor`); `ont.supplier` = distinct vendors (1,961-1,975 expected; exact count
    recorded); every event has >= 1 `ont.event_object` row".

    Amended numbers: `ont.employee` = 628 (PHASE_3_SPEC_LOADER.md, MEASUREMENTS section 4: the XES
    User set has 628 values, 608 + 20 `batch_*`); `ont.supplier` = 1,975 (exact count recorded in
    MEASUREMENTS section 1). Events are counted without the rows the planter inserted afterwards
    (ADR-17 item 3), so the plan's 1,595,923 still holds."""
    keep = planted_insert_filter(owner, "e", "process_event")
    assert (
        one(
            owner,
            "SELECT count(*) FROM ont.process_event AS e "  # noqa: S608 - fixed text
            f"WHERE e._src_system = 'bpi' AND {keep}",
        )
        == BPI_EVENTS
    )
    assert one(owner, "SELECT count(*) FROM ont.po_item WHERE _src_system = 'bpi'") == BPI_CASES
    assert (
        one(owner, "SELECT count(*) FROM ont.purchase_order WHERE _src_system = 'bpi'")
        == BPI_ORDERS
    )
    users = one(owner, "SELECT count(DISTINCT user_code) FROM stg.bpi_event")
    assert users == 628
    assert one(owner, "SELECT count(*) FROM ont.employee WHERE _src_system = 'bpi'") == users
    assert (
        one(
            owner,
            "SELECT count(*) FROM ont.employee WHERE _src_system = 'bpi' AND is_system_actor "
            "AND user_code LIKE 'batch\\_%%'",  # %% : psycopg reads % as a placeholder
        )
        == 20
    )
    assert (
        one(
            owner, "SELECT count(*) FROM ont.employee WHERE _src_system = 'bpi' AND is_system_actor"
        )
        == 20
    )
    vendors = one(owner, "SELECT count(DISTINCT vendor) FROM stg.bpi_case")
    assert vendors == 1_975
    assert one(owner, "SELECT count(*) FROM ont.supplier WHERE _src_system = 'bpi'") == vendors
    orphans = one(
        owner,
        "SELECT count(*) FROM ont.process_event AS e WHERE e._src_system = 'bpi' AND NOT EXISTS "
        "(SELECT 1 FROM ont.event_object AS o WHERE o.event_id = e.id)",
    )
    assert orphans == 0


# --- G3.4 ------------------------------------------------------------------------------------


def test_g3_4_dirt_is_kept(owner: Conn) -> None:
    """G3.4 passes when: "Events dated before 2018 (the 1948 rows) and after 2019 are in
    `ont.process_event` unchanged, with `ts_quality` set; count equals `stg`".

    Amended (PHASE_3_SPEC_LOADER.md, MEASUREMENTS section 7 item 3): the out-of-range set is 318
    `PRE_2018` events (10 of them from 1948) and 2 `FUTURE`, not only the 1948 rows. The count in
    ont equals stg once the planter's inserted events are left out (ADR-17 item 3).

    Like with like (ADR-17 item 3): every event the planter touched (any op in trainer.planted_value,
    matched by ont id, or by stg event_id on the stg side) is left out of both sides, because the
    planter changes ts_quality and occurred_at of some BPI events on purpose. The 318 / 2 asserts
    stay on the full stg counts."""
    stg = dict(rows(owner, "SELECT ts_quality, count(*) FROM stg.bpi_event GROUP BY 1"))
    assert stg["PRE_2018"] == 318
    assert stg["FUTURE"] == 2
    untouched = planted_touched_filter(owner, "e", "process_event")
    ont = dict(
        rows(
            owner,
            "SELECT e.ts_quality, count(*) FROM ont.process_event AS e "  # noqa: S608 - fixed text
            f"WHERE e._src_system = 'bpi' AND {untouched} GROUP BY 1",
        )
    )
    stg_kept = dict(
        rows(
            owner,
            "SELECT s.ts_quality, count(*) FROM stg.bpi_event AS s "  # noqa: S608 - fixed text
            f"WHERE {planted_touched_source_filter(owner, 's')} GROUP BY 1",
        )
    )
    assert ont == stg_kept
    # Untouched rows only: any out-of-range row that still differs from stg is dirt that was lost.
    changed = one(
        owner,
        "SELECT count(*) FROM stg.bpi_event AS s JOIN ont.process_event AS e "  # noqa: S608 - fixed text
        "ON e._src_system = 'bpi' AND e._src_record_id = s.event_id "
        f"AND {untouched} "
        "WHERE s.ts_quality IN ('PRE_2018', 'FUTURE') "
        "AND (e.occurred_at <> s.occurred_at OR e.ts_quality <> s.ts_quality)",
    )
    assert changed == 0, f"{changed} untouched out-of-range rows differ from stg"


# --- G3.5 ------------------------------------------------------------------------------------


def test_g3_5_every_column_has_one_property_row(owner: Conn) -> None:
    """G3.5 passes when: "Every `ont` column (except technical columns) has exactly one
    `ont.property` row" (checked for every column of every table but the catalog itself)."""
    columns = rows(
        owner,
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'ont' AND table_name <> 'property'",
    )
    counts = {
        (str(t), str(n)): int(c)
        for t, n, c in rows(
            owner, "SELECT object_type, name, count(*) FROM ont.property GROUP BY 1, 2"
        )
    }
    bad = [f"{t}.{c}" for t, c in columns if counts.get((str(t), str(c))) != 1]
    assert bad == []


def test_g3_5_provenance_columns_never_null(owner: Conn) -> None:
    """G3.5 passes when: "every row has non-null `_src_system`, `_src_record_id`, `_load_id`,
    `_loaded_at`" (every ont table that carries them)."""
    tables = [
        str(r[0])
        for r in rows(
            owner,
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'ont' "
            "AND column_name IN ('_src_system', '_src_record_id', '_load_id', '_loaded_at') "
            "GROUP BY 1 HAVING count(*) = 4 ORDER BY 1",
        )
    ]
    assert {"process_event", "po_item", "purchase_order", "invoice", "employee"} <= set(tables)
    for table in tables:
        nulls = one(
            owner,
            f"SELECT count(*) FROM ont.{table} WHERE _src_system IS NULL "  # noqa: S608 - names from the catalog
            "OR _src_record_id IS NULL OR _load_id IS NULL OR _loaded_at IS NULL",
        )
        assert nulls == 0, table


def test_g3_5_provenance_yaml_matches_catalog(owner: Conn) -> None:
    """G3.5 passes when: "`packs/p2p/provenance.yaml` matches the catalog" (same table, column and
    class for every property and link of the pack, against `ont.property`)."""
    live = {
        (str(t), str(n), str(k))
        for t, n, k in rows(owner, "SELECT object_type, name, provenance_class FROM ont.property")
        if str(t) not in NON_OBJECT_TABLES
    }
    pack = provenance_triples()
    assert pack - live == set(), f"in the pack but not the catalog: {sorted(pack - live)[:5]}"
    assert live - pack == set(), f"in the catalog but not the pack: {sorted(live - pack)[:5]}"


# --- G3.6 ------------------------------------------------------------------------------------


def test_g3_6_quantity_times_price_equals_net_value(owner: Conn) -> None:
    """G3.6 passes when: "For every item, `quantity x unit_price_eur` = observed `net_value_eur`
    within 0.01 EUR"."""
    bad = one(
        owner,
        "SELECT count(*) FROM ont.po_item WHERE quantity IS NULL OR unit_price_eur IS NULL "
        "OR abs(quantity * unit_price_eur - net_value_eur) > 0.01",
    )
    assert bad == 0


def test_g3_6_synthetic_lei_valid(owner: Conn) -> None:
    """G3.6 passes when: "every synthetic LEI passes the ISO 17442 mod-97 check"."""
    leis = [
        str(r[0])
        for r in rows(owner, "SELECT lei FROM ont.legal_entity WHERE _src_system = 'synthetic'")
    ]
    assert len(leis) > 0
    assert [x for x in leis if not lei_valid(x)] == []


def test_g3_6_synthetic_lei_absent_from_gleif(owner: Conn) -> None:
    """G3.6 passes when: every synthetic LEI is "absent from GLEIF L1" (one streamed pass over the
    golden copy lei2 file in data/raw/gleif; nothing is extracted to disk)."""
    zips = sorted((REPO / "data" / "raw" / "gleif").glob("*lei2*.zip"))
    if not zips:
        pytest.skip("the GLEIF golden copy L1 file is not in data/raw/gleif")
    ours = {
        str(r[0])
        for r in rows(owner, "SELECT lei FROM ont.legal_entity WHERE _src_system = 'synthetic'")
    }
    clash = [lei for (lei,) in iter_records(zips[-1], "lei2", ("LEI",)) if lei in ours]
    assert clash == []


def test_g3_6_synthetic_columns_are_classed(owner: Conn) -> None:
    """G3.6 passes when: "every synthetic column is classed `synthetic` or `assigned_for_teaching`".
    The recorded list is `SYNTH_COLUMNS` (loader spec 2.7): 24 columns `synthetic` or
    `assigned_for_teaching`, and one `derived` (`invoice.due_date`, computed from the synthetic
    payment terms); the catalog must give each the class listed."""
    wrong: list[str] = []
    for (table, column), expected in SYNTH_COLUMNS.items():
        live = one(
            owner,
            "SELECT provenance_class FROM ont.property WHERE object_type = %s AND name = %s",
            (table.removeprefix("ont."), column),
        )
        if live != expected:
            wrong.append(f"{table}.{column}: {live} != {expected}")
    assert wrong == []
    assert {v for v in SYNTH_COLUMNS.values()} <= {"synthetic", "assigned_for_teaching", "derived"}


# --- G3.7 ------------------------------------------------------------------------------------


def test_g3_7_objects_and_events_loaded(owner: Conn) -> None:
    """G3.7 passes when: "4,493 objects and 8,300 events loaded" (and the ontology holds the 870
    orders with one item each, 900 goods receipts, invoices and payments, 50 suppliers)."""
    assert one(owner, "SELECT count(*) FROM stg.sim_object") == 4493
    assert one(owner, "SELECT count(*) FROM stg.sim_event") == 8300
    expected = {
        "supplier": 50,
        "purchase_requisition": 1000,
        "purchase_order": 870,
        "po_item": 870,
        "goods_receipt": 900,
        "invoice": 900,
        "payment": 900,
        "process_event": 8300,
    }
    for table, count in expected.items():
        got = one(owner, f"SELECT count(*) FROM ont.{table} WHERE _src_system = 'sim'")  # noqa: S608
        assert got == count, table
    assert (
        one(
            owner,
            "SELECT count(*) FROM ont.process_event AS e WHERE e._src_system = 'sim' AND NOT "
            "EXISTS (SELECT 1 FROM ont.event_object AS o WHERE o.event_id = e.id)",
        )
        == 0
    )


def test_g3_7_orders_ok_and_hold(owner: Conn) -> None:
    """G3.7 passes when: "870 orders: 803 OK, 67 HOLD; PO3411 OK, supplier Supplier14"."""
    found = sim_p2p.answers(owner)
    assert (found.orders, found.ok, found.hold) == (870, 803, 67)
    assert found.po3411_ok is True
    assert found.po3411_supplier == "sup.sim.Supplier14"


def test_g3_7_exercise_1(owner: Conn) -> None:
    """G3.7 passes when: "exercise 1 (77 mismatch events on 77 orders, 8 overlap with the 67; 30
    orders with two invoices; 41 reused invoice IDs, 44 held orders touch one)" answered by SQL
    over `ont`."""
    found = sim_p2p.answers(owner)
    assert (found.mismatch_events, found.mismatch_orders) == (77, 77)
    assert found.mismatch_and_held == 8
    assert found.held_two_invoices == 30
    assert found.reused_invoice_numbers == 41
    assert found.held_touching_reused == 44


def test_g3_7_exercise_2(owner: Conn) -> None:
    """G3.7 passes when: "exercise 2 (0 late; 900 payment links 16-33 days early)"."""
    found = sim_p2p.answers(owner)
    assert found.payment_links == 900
    assert found.late_payments == 0
    assert (found.min_days_early, found.max_days_early) == (16, 33)


def test_g3_7_exercise_4(owner: Conn) -> None:
    """G3.7 passes when: "exercise 4 (A 20/223, B 43/388, C 34/289)" (held orders over orders sent,
    per supplier rating)."""
    assert sim_p2p.answers(owner).rating == {"A": (20, 223), "B": (43, 388), "C": (34, 289)}


def test_g3_7_reused_invoice_ids_keyed_per_order_with_dq1(owner: Conn) -> None:
    """G3.7 passes when: "reused invoice IDs keyed per (invoice, order) with a DQ1 row each": 83
    DQ1 rows over 41 reused invoice numbers (loader smoke test, recorded in the build log), each
    tied to an invoice."""
    found = sim_p2p.answers(owner)
    assert found.dq1_invoice_numbers == 41
    assert found.dq1_rows == 83
    assert (
        one(
            owner,
            "SELECT count(*) FROM ont.exception WHERE rule_id = 'DQ1' AND invoice_id IS NULL",
        )
        == 0
    )


# --- G3.8 ------------------------------------------------------------------------------------


def _leaf_counts(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        if "inserted" in node and "updated" in node:
            yield node
        else:
            for value in node.values():
                yield from _leaf_counts(value)


@pytest.mark.parametrize("step", ["stage_xes", "stage_ocel", "sim_p2p", "build_ont", "synth"])
def test_g3_8_latest_run_changed_nothing(owner: Conn, step: str) -> None:
    """G3.8 passes when: "A second run of land, stage, synth, build-ont and bridge reports 0
    inserts, 0 updates, 0 deletes". Read-only form: the latest finished `ops.load_run` row of the
    step (a re-run, recorded by the loader) shows 0 inserted and 0 updated in every table. `land`
    keeps one manifest row per file (its re-run is a skip) and `bridge` needs open-foundry (G3.9)."""
    found = rows(
        owner,
        "SELECT counts FROM ops.load_run WHERE step = %s AND status = 'ok' "
        "ORDER BY started_at DESC LIMIT 2",
        (step,),
    )
    if len(found) < 2:
        pytest.skip(f"{step} has run once: no second run is recorded")
    leaves = list(_leaf_counts(found[0][0]))
    assert leaves, f"{step}: the run recorded no counts"
    assert all(leaf["inserted"] == 0 and leaf["updated"] == 0 for leaf in leaves)


def test_g3_8_generator_hashes_equal_across_runs(owner: Conn) -> None:
    """G3.8 passes when: "generator output hashes equal across two runs with the same seed" (every
    synthetic generator with 2 or more recorded runs under one seed fingerprint has one
    `output_sha256`)."""
    found = rows(
        owner,
        "SELECT generator, seed_fingerprint, count(*), count(DISTINCT output_sha256) "
        "FROM stg.syn_run WHERE finished_at IS NOT NULL GROUP BY 1, 2",
    )
    assert any(int(r[2]) >= 2 for r in found), "no generator has run twice"
    assert [r[0] for r in found if int(r[2]) >= 2 and int(r[3]) != 1] == []


def test_g3_8_land_manifest_has_one_row_per_file(owner: Conn) -> None:
    """G3.8 passes when: a re-run of land makes no change: the manifest (`raw.manifest`) has one
    row per landed file, checksums unique."""
    total = one(owner, "SELECT count(*) FROM raw.manifest")
    distinct = one(owner, "SELECT count(DISTINCT (source_uri, content_hash)) FROM raw.manifest")
    assert total == distinct and total > 0
