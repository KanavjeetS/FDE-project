"""Runs the synthetic generators in dependency order (Phase 3, task 3.9; spec §2.6).

ORDER is the order of the generators: qty_price before prices (B6 needs the quantities of B1). Each
generator runs in its own transaction, and its stg.syn_run row is written in that transaction, so a
generator is either fully recorded or not written at all. SYNTH_COLUMNS lists every column the
layer writes, with the provenance class the catalog must hold for it (checked in the live tests).

content_hash gives the per-table content hash used by the G3.8 chain checks: sha256 over id and
_ont_hash in id order, plus the two price columns of process_event.

CLI: `python -m ct_loader.synth.run [--only qty_price,prices]`. It refuses to start below 15 GB of
free disk (diskguard), needs CT_SYNTH_SEED, writes one ops.load_run row (step synth) and prints the
counts, one line per generator (name, version, output hash) and the seed fingerprint. The seed
itself is never printed or stored.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

import psycopg

from ct_dataplane.db import REPO_ROOT, settings
from ct_loader import runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.diskguard import require_free
from ct_loader.runlog import format_counts
from ct_loader.synth import authority, email, invoice_no, lei, prices, promised, qty_price, terms
from ct_loader.synth.common import (
    GenResult,
    fingerprint,
    record_run,
    seed_from_env,
    stream,
)

Conn = psycopg.Connection[tuple[object, ...]]
Generate = Callable[..., GenResult]
_TABLE_PREFIX: Final[str] = "ont."
_NAME_CHARS: Final[frozenset[str]] = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")

ORDER: Final[tuple[str, ...]] = (
    "qty_price",
    "promised",
    "invoice_no",
    "terms",
    "authority",
    "prices",
    "lei",
    "email",
)

GENERATORS: dict[str, Generate] = {
    "qty_price": qty_price.generate,
    "promised": promised.generate,
    "invoice_no": invoice_no.generate,
    "terms": terms.generate,
    "authority": authority.generate,
    "prices": prices.generate,
    "lei": lei.generate,
    "email": email.generate,
}

# (table, column) -> the class the catalog must give it. Table names carry the ont. prefix, as in
# the counts; the catalog's object_type is the table name without it.
SYNTH_COLUMNS: Final[Mapping[tuple[str, str], str]] = {
    ("ont.po_item", "quantity"): "synthetic",
    ("ont.po_item", "unit_price_eur"): "synthetic",
    ("ont.goods_receipt", "quantity"): "synthetic",
    ("ont.po_item", "promised_date"): "synthetic",
    ("ont.invoice", "supplier_invoice_no"): "synthetic",
    ("ont.supplier", "payment_terms"): "synthetic",
    ("ont.invoice", "due_date"): "derived",
    ("ont.employee", "approval_limit_eur"): "synthetic",
    ("ont.purchase_order", "approved_by_id"): "assigned_for_teaching",
    ("ont.process_event", "price_before_eur"): "synthetic",
    ("ont.process_event", "price_after_eur"): "synthetic",
    ("ont.legal_entity", "lei"): "synthetic",
    ("ont.legal_entity", "legal_name"): "synthetic",
    ("ont.legal_entity", "status"): "synthetic",
    ("ont.legal_entity", "jurisdiction"): "synthetic",
    ("ont.legal_entity", "reporting_exceptions"): "synthetic",
    ("ont.legal_entity", "parent_id"): "assigned_for_teaching",
    ("ont.supplier", "legal_entity_id"): "assigned_for_teaching",
    ("ont.supplier", "contact_email"): "synthetic",
    ("ont.email", "message_id"): "synthetic",
    ("ont.email", "subject"): "synthetic",
    ("ont.email", "sent_at"): "synthetic",
    ("ont.email", "direction"): "synthetic",
    ("ont.email", "status"): "synthetic",
    ("ont.email", "supplier_id"): "assigned_for_teaching",
}


def check_table(table: str) -> str:
    """An ont table name (ont.<plain name>). Only checked names are formatted into SQL."""
    if not table.startswith(_TABLE_PREFIX):
        raise ValueError(f"not an ont table name: {table!r}")
    name = table.removeprefix(_TABLE_PREFIX)
    if not name or name[0].isdigit() or not set(name) <= _NAME_CHARS:
        raise ValueError(f"not an ont table name: {table!r}")
    return table


def parse_only(text: str | None) -> tuple[str, ...] | None:
    """The generator names of --only (comma separated), or None for all of them."""
    if text is None:
        return None
    names = tuple(part.strip() for part in text.split(",") if part.strip())
    unknown = sorted(set(names) - set(ORDER))
    if unknown or not names:
        raise ValueError(f"unknown generator: {', '.join(unknown) or '(none given)'}")
    return names


def digest_rows(rows: Iterable[Sequence[object]]) -> str:
    """sha256 over the rows in the order given; NULL and the text 'None' stay distinct."""
    digest = hashlib.sha256()
    for row in rows:
        line = json.dumps(
            [None if value is None else str(value) for value in row],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        digest.update(line.encode("utf-8") + b"\n")
    return digest.hexdigest()


def content_hash(conn: Conn, table: str) -> str:
    """The content hash of one ont table (spec §2.6), read in id order through a named cursor."""
    name = check_table(table)
    columns = ["id", "_ont_hash"]
    if name == "ont.process_event":
        columns += ["price_before_eur", "price_after_eur"]
    query = f"SELECT {', '.join(columns)} FROM {name} ORDER BY id"  # noqa: S608
    rows = stream(lambda: conn.cursor(name="syn_content_hash"), query, {})
    return digest_rows(tuple(row[column] for column in columns) for row in rows)


def run(
    conn: Conn,
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
    only: Sequence[str] | None = None,
) -> dict[str, GenResult]:
    """Run the generators (all, or `only`, still in ORDER); return each result by generator name.

    Every generator and its stg.syn_run row commit together: the outer transaction holds both, and
    the generator's own transaction is a savepoint inside it.
    """
    selected = list(ORDER) if only is None else [name for name in ORDER if name in set(only)]
    unknown = sorted(set(only or ()) - set(ORDER))
    if unknown:
        raise ValueError(f"unknown generator: {', '.join(unknown)}")
    seed_fp = fingerprint(seed)
    results: dict[str, GenResult] = {}
    for name in selected:
        with conn.transaction():
            result = GENERATORS[name](conn, seed=seed, load_id=load_id, loaded_at=loaded_at)
            record_run(
                conn.cursor(),
                load_id=load_id,
                generator=result.name,
                version=result.version,
                seed_fp=seed_fp,
                params=result.params,
                rows_out=result.rows_out,
                output_sha256=result.output_sha256,
                counts=result.counts,
                finished_at=loaded_at,
            )
        results[name] = result
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic layer (Phase 3, task 3.9).")
    parser.add_argument("--only", default=None, help="comma-separated generator names")
    args = parser.parse_args(argv)
    try:
        only = parse_only(args.only)
    except ValueError as error:
        parser.error(str(error))
    require_free(REPO_ROOT)
    seed = seed_from_env(settings())
    now = datetime.now(UTC)
    load_id = new_load_id("synth", now)
    conn = connect_loader()
    try:
        runlog.start(conn, step="synth", load_id=load_id, started_at=now)
        conn.commit()
        try:
            results = run(conn, seed=seed, load_id=load_id, loaded_at=now, only=only)
            flat = {
                f"{name}:{table}": count
                for name, result in results.items()
                for table, count in result.counts.items()
            }
            runlog.finish(
                conn, load_id=load_id, status="ok", counts=flat, finished_at=datetime.now(UTC)
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            runlog.finish(
                conn, load_id=load_id, status="failed", counts={}, finished_at=datetime.now(UTC)
            )
            conn.commit()
            raise
    finally:
        conn.close()
    print(format_counts(flat))
    for name, result in results.items():
        print(f"{name} {result.version} {result.output_sha256}")
    print(f"seed_fingerprint {fingerprint(seed)}")
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"peak RSS {peak_mib:.0f} MiB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
