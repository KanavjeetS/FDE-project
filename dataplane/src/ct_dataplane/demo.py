"""Gate 1 demo: one fixture of every connector, loaded into Postgres (Phase 1, task 1.8).

`make ingest-demo` runs three checks and exits non-zero if the second or third one fails:

1. First run: every fixture from the saved cursors in ops.cursor. On a fresh database this loads
   each connector's sample; on later runs it loads nothing new.
2. Second run: every fixture read again from the start with empty cursors. Every item is already
   stored, so 0 new rows.
3. Changed copy: a scratch copy of the tabular fixtures with one stamped row appended to
   orders.csv. Exactly one new version.

Check 3 keeps its cursors and dead letters in memory, so no demo cursor is left in ops.cursor.
Its new version stays in raw.manifest, because versions are kept by design: each run adds one
stamped version of orders.csv.

The fixtures are synthetic. Nothing here opens a network connection: the REST and SharePoint
connectors read mock pages from the fixture folder, and the SSRF guard still resolves each host.
"""

from __future__ import annotations

import json
import random
import shutil
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.connector import Connector
from ct_dataplane.connectors.erpnext import ErpnextConnector
from ct_dataplane.connectors.gleif import GleifConnector
from ct_dataplane.connectors.local_files import LocalFilesConnector
from ct_dataplane.connectors.mysql_mariadb import MysqlMariadbConnector
from ct_dataplane.connectors.postgres_cdc import PostgresCdcConnector
from ct_dataplane.connectors.rest_api import RestApiConnector
from ct_dataplane.connectors.sharepoint import SharepointConnector
from ct_dataplane.connectors.tabular import TabularConnector
from ct_dataplane.connectors.xes_ocel import XesOcelConnector
from ct_dataplane.cursor import CursorStore, InMemoryCursorStore, SqlCursorStore
from ct_dataplane.db import REPO_ROOT, connect, settings
from ct_dataplane.dead_letter import DeadLetterSink, InMemoryDeadLetters, SqlDeadLetters
from ct_dataplane.pg import PgExecutor
from ct_dataplane.runner import EnvelopeSink, RunSummary, run_incremental
from ct_dataplane.sinks import SqlEnvelopeSink

FIXTURES = REPO_ROOT / "tests" / "fixtures"
REST_START = "https://api.partner.test/items?page=1"
SHAREPOINT_START = "https://graph.partner.test/v1.0/drives/b-syn/root/delta"
DEMO_HOSTS: dict[str, list[str]] = {
    "api.partner.test": ["93.184.216.34"],
    "graph.partner.test": ["52.96.0.10"],
    "graph.example.invalid": ["52.96.0.11"],
}
CHANGED_FILE = "orders.csv"
CHANGED_ROW = "PO-DEMO-{stamp},Demo Supplier,1.00,EUR,2026-12-08\n"
ATTEMPTS = 3
BASE_SECONDS = 0.1
CAP_SECONDS = 1.0
FINANCE = ("group:finance",)
OPS = ("group:ops",)
PROCESS = ("group:process-mining",)
REFERENCE = ("group:partner-reference",)
SALES = ("group:sales",)
PROCUREMENT = ("group:procurement",)
PARTNER = ("group:partner-feed",)


def _resolve(host: str) -> list[str]:
    if host not in DEMO_HOSTS:
        raise OSError(f"the demo has no address for {host}")
    return DEMO_HOSTS[host]


def _rest_transport(url: str) -> bytes:
    if url != REST_START:
        raise OSError(f"the demo has no page for {url}")
    return (FIXTURES / "rest_api" / "page1.json").read_bytes()


def _graph_transport(url: str) -> bytes:
    if url == SHAREPOINT_START:
        return (FIXTURES / "sharepoint" / "delta_page1.json").read_bytes()
    # A later read asks for the delta link: Graph reports no change since, so the page is empty.
    return json.dumps({"value": [], "@odata.deltaLink": url}).encode("utf-8")


def build_connectors(fixtures: Path, *, load_id: str, ingested_at: datetime) -> list[Connector]:
    """One connector per source type built in Phase 1. s3 and documents wait for approval."""
    return [
        TabularConnector(
            fixtures / "tabular",
            acl_principals=FINANCE,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        LocalFilesConnector(
            fixtures / "local_files",
            acl_principals=OPS,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        XesOcelConnector(
            fixtures / "xes_ocel",
            acl_principals=PROCESS,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        GleifConnector(
            fixtures / "gleif",
            acl_principals=REFERENCE,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        PostgresCdcConnector(
            fixtures / "postgres_cdc" / "changes.jsonl",
            table="orders",
            primary_key="order_id",
            acl_principals=FINANCE,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        MysqlMariadbConnector(
            fixtures / "mysql_mariadb" / "customers.csv",
            table="customers",
            primary_key="customer_id",
            watermark="created_at",
            acl_principals=SALES,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        ErpnextConnector(
            fixtures / "erpnext" / "supplier_list.json",
            doctype="Supplier",
            acl_principals=PROCUREMENT,
            load_id=load_id,
            ingested_at=ingested_at,
        ),
        RestApiConnector(
            REST_START,
            acl_principals=PARTNER,
            load_id=load_id,
            ingested_at=ingested_at,
            resolve=_resolve,
            transport=_rest_transport,
        ),
        SharepointConnector(
            SHAREPOINT_START,
            load_id=load_id,
            ingested_at=ingested_at,
            resolve=_resolve,
            transport=_graph_transport,
        ),
    ]


def run_pass(
    connectors: Sequence[Connector],
    *,
    load_id: str,
    sink: EnvelopeSink,
    cursors: CursorStore,
    dead_letters: DeadLetterSink,
) -> dict[str, RunSummary]:
    rng = random.Random(0)  # noqa: S311 - seeded retry jitter for the demo, not security
    return {
        connector.name: run_incremental(
            connector,
            load_id=load_id,
            sink=sink,
            cursors=cursors,
            dead_letters=dead_letters,
            attempts=ATTEMPTS,
            base=BASE_SECONDS,
            cap=CAP_SECONDS,
            rng=rng,
        )
        for connector in connectors
    }


def changed_copy_check(
    *, sink: EnvelopeSink, stamp: str, load_id: str, ingested_at: datetime
) -> RunSummary:
    """Run the tabular connector on a scratch copy in which orders.csv has one more row."""
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "tabular"
        shutil.copytree(FIXTURES / "tabular", root)
        target = root / CHANGED_FILE
        data = target.read_bytes()
        if not data.endswith(b"\n"):
            data += b"\n"
        target.write_bytes(data + CHANGED_ROW.format(stamp=stamp).encode("utf-8"))
        connector = TabularConnector(
            root,
            acl_principals=FINANCE,
            load_id=load_id,
            ingested_at=ingested_at,
        )
        return run_incremental(
            connector,
            load_id=load_id,
            sink=sink,
            cursors=InMemoryCursorStore(),
            dead_letters=InMemoryDeadLetters(),
            attempts=ATTEMPTS,
            base=BASE_SECONDS,
            cap=CAP_SECONDS,
            rng=random.Random(0),  # noqa: S311 - seeded retry jitter, not security
        )


def _print_pass(title: str, summaries: dict[str, RunSummary]) -> None:
    print(title)
    print(f"  {'connector':<16}{'new':>5}{'duplicate':>11}{'dead':>6}")
    for name, summary in summaries.items():
        print(f"  {name:<16}{summary.new:>5}{summary.duplicate:>11}{summary.dead_lettered:>6}")


def main() -> int:
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    with connect(settings()) as conn:
        db = PgExecutor(conn)
        sink = SqlEnvelopeSink(db)
        first = run_pass(
            build_connectors(FIXTURES, load_id=f"demo-{stamp}-first", ingested_at=now),
            load_id=f"demo-{stamp}-first",
            sink=sink,
            cursors=SqlCursorStore(db),
            dead_letters=SqlDeadLetters(db),
        )
        again = run_pass(
            build_connectors(FIXTURES, load_id=f"demo-{stamp}-again", ingested_at=now),
            load_id=f"demo-{stamp}-again",
            sink=sink,
            cursors=InMemoryCursorStore(),
            dead_letters=InMemoryDeadLetters(),
        )
        changed = changed_copy_check(
            sink=sink,
            stamp=stamp,
            load_id=f"demo-{stamp}-changed",
            ingested_at=now,
        )
    _print_pass("1. First run, saved cursors", first)
    _print_pass("2. Second run, every fixture read again", again)
    print(
        f"3. Changed copy of tabular/{CHANGED_FILE}: {changed.new} new version, "
        f"{changed.duplicate} duplicate, {changed.dead_lettered} dead letter"
    )
    failures: list[str] = []
    again_new = sum(summary.new for summary in again.values())
    if again_new:
        failures.append(f"second run ingested {again_new} new rows, expected 0")
    if changed.new != 1:
        failures.append(f"changed copy ingested {changed.new} new versions, expected 1")
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    print("Gate 1 demo checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
