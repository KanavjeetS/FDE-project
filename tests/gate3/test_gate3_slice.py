"""Gate 3, G3.9: the slice in open-foundry (task 3.22; spec 6, 3.22 (G3.9)).

Skipped with a reason when the foundry containers are stopped. The checks only read: the bridge
runs with `--check` (reconcile only: no token, no write) and the open-foundry database is queried
in a read-only session. A second `make bridge` run is not made here: it writes, and `--check` clean
with `tuples_extra=0` is the read-only form of "0 changes".
"""

from __future__ import annotations

import subprocess
import sys
import urllib.error
import urllib.request

import psycopg
import pytest
from gate3_support import SAMPLE, SAMPLE_SIZE, one, rows

from ct_dataplane.bridge.slice import SLICE_WHERE, load_slice
from ct_dataplane.db import REPO_ROOT, settings

BRIDGE_TIMEOUT = 900
TENANT = "ct"


@pytest.fixture(scope="module")
def foundry_values() -> dict[str, str]:
    values = settings()
    api = values.get("OF_API_URL", "http://localhost:4000").rstrip("/")
    try:
        with urllib.request.urlopen(f"{api}/health", timeout=5) as response:  # noqa: S310 - local
            status = response.status
    except (OSError, urllib.error.URLError):
        pytest.skip("open-foundry is not running (api-gateway does not answer): make up-foundry")
    if status != 200:
        pytest.skip(f"open-foundry api-gateway /health returned HTTP {status}")
    return values


def _of_connect(values: dict[str, str]) -> psycopg.Connection[tuple[object, ...]]:
    try:
        return psycopg.connect(
            host=values.get("POSTGRES_HOST", "127.0.0.1"),
            port=int(values.get("POSTGRES_PORT", "5433")),
            dbname=values.get("POSTGRES_DB", "openfoundry"),
            user=values.get("POSTGRES_USER", "openfoundry"),
            password=values.get("POSTGRES_PASSWORD", ""),
            connect_timeout=10,
            autocommit=True,
            options="-c default_transaction_read_only=on",
        )
    except psycopg.OperationalError:
        pytest.skip("the open-foundry database is not reachable")


def test_g3_9_reconciliation_clean(foundry_values: dict[str, str]) -> None:
    """G3.9 passes when: "Reconciliation clean: open-foundry holds exactly the slice (sample POs
    and their items, receipts, invoices, payments; all suppliers, legal entities, employees)",
    and "second bridge run = 0 changes" (read-only form: `tuples_extra = 0`, nothing missing,
    orphaned, drifted or soft-deleted)."""
    run = subprocess.run(
        [sys.executable, "-m", "ct_dataplane.bridge.run", "--check"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=BRIDGE_TIMEOUT,
        check=False,
    )
    assert run.returncode == 0, f"bridge --check exited {run.returncode}: {run.stdout[-400:]}"
    assert "reconcile: clean" in run.stdout, run.stdout[-400:]
    assert "tuples_extra=0" in run.stdout and "tuples_missing=0" in run.stdout, run.stdout[-400:]
    for name in ("missing", "orphaned", "soft_deleted", "hash_mismatch", "value_drift"):
        assert f"{name}=0" in run.stdout, f"{name} is not 0: {run.stdout[-400:]}"


def test_g3_9_no_fixture_rows_left(foundry_values: dict[str, str]) -> None:
    """G3.9 passes when: "0 fixture rows left" (no live open-foundry object row with srcSystem =
    'fixture'). Live means `_deleted_at IS NULL`: the bulk route soft-deletes, so removed fixture rows
    stay flagged deleted for audit; the `*_history` tables are version snapshots, not object rows."""
    checked = 0
    with _of_connect(foundry_values) as conn:
        tables = [
            str(r[0])
            for r in rows(
                conn,
                "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' "
                "AND column_name IN ('src_system', '_src_system') "
                "AND right(table_name, 8) <> '_history' ORDER BY 1",
            )
        ]
        for table in tables:
            column = str(
                one(
                    conn,
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = "
                    "'public' AND table_name = %s AND column_name IN ('src_system', '_src_system')",
                    (table,),
                )
            )
            query = (
                "SELECT count(*) FILTER (WHERE _deleted_at IS NULL), "  # noqa: S608
                "count(*) FILTER (WHERE _deleted_at IS NOT NULL), count(*) "
                f'FROM public."{table}" WHERE _tenant_id = %s AND "{column}" = %s'
            )
            live_rows, flagged, total = rows(conn, query, (TENANT, "fixture"))[0]
            assert int(live_rows) == 0, f"live fixture rows in {table}: {live_rows}"
            assert int(flagged) == int(total), f"fixture rows in {table} not flagged deleted"
            checked += 1
    if checked == 0:
        pytest.skip("no open-foundry table exposes a source-system column")


def test_g3_9_slice_is_the_sample(foundry_values: dict[str, str]) -> None:
    """G3.9 passes when: open-foundry holds "exactly the slice (sample POs ...)": the live sample
    POs (SAMPLE_SIZE, 500 under D13 / ADR-18, data/work/sample.jsonl) are the live purchase orders,
    and every live item is on one of them (soft-deleted rows, `_deleted_at` set, are not counted)."""
    sha = SAMPLE.with_name("sample.sha256")
    if not SAMPLE.is_file() or not sha.is_file():
        pytest.skip("data/work/sample.jsonl or its sha256 sidecar is missing: run make sample")
    wanted = set(load_slice(SAMPLE, sha).po_keys)
    assert len(wanted) == SAMPLE_SIZE
    assert "purchase_order" in SLICE_WHERE and "po_item" in SLICE_WHERE
    with _of_connect(foundry_values) as conn:
        live = {
            str(r[0])
            for r in rows(
                conn,
                "SELECT _id FROM public.purchase_order WHERE _tenant_id = %s "
                "AND _deleted_at IS NULL",
                (TENANT,),
            )
        }
        items = int(
            one(
                conn,
                "SELECT count(*) FROM public.po_item AS i WHERE i._tenant_id = %s "
                "AND i._deleted_at IS NULL",
                (TENANT,),
            )
        )
        on_slice = int(
            one(
                conn,
                "SELECT count(*) FROM public.po_item AS i WHERE i._tenant_id = %s "
                "AND i._deleted_at IS NULL AND EXISTS (SELECT 1 FROM public.has_item AS h "
                "WHERE h._tenant_id = i._tenant_id AND h._deleted_at IS NULL "
                "AND h._from_id = i._id AND h._to_id = ANY(%s))",
                (TENANT, sorted(wanted)),
            )
        )
    assert live == wanted, f"open-foundry holds {len(live)} live POs; the slice has {len(wanted)}"
    assert items > 0
    assert on_slice == items, f"{items - on_slice} live items are not on a slice purchase order"
