"""The bridge CLI: sync ont to open-foundry, write org tuples, then reconcile (Phase 2, task 2.17).

    uv run python -m ct_dataplane.bridge.run [--check] [--no-reconcile] [--ont-wins]
                                             [--batch-size N] [--show-keys]

Order (spec 2.7): token, then the write-back pre-read, object batches, link batches, org tuples,
then the reconciliation. `--check` only reconciles (no token, no write). `--ont-wins` overrides the
write-back hold-back rule (owner decision 2): a held row is sent, and its action value is replaced.

Exit codes: 0 done and clean; 1 reconciliation not clean; 2 usage or configuration; 3 a batch or a
tuple write refused, or retries exhausted; 4 ont integrity (hash mismatch, bad key, NULL in a
required property); 5 authentication. Output is counts only. Secrets, tokens, response bodies and
property values are never printed; keys are printed only for held rows (owner decision 2, Invoice
and PurchaseOrder only) and with --show-keys (never Employee or Email).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Final, Protocol, TextIO

import psycopg

from ct_dataplane.bridge.batcher import (
    LINK_PHASE,
    OBJECT_PHASE,
    ROUTE_MAX_OPS,
    Batch,
    Batcher,
    new_run_id,
)
from ct_dataplane.bridge.client import (
    AuthFailure,
    BadResponse,
    BatchRefused,
    BulkClient,
    ConfigError,
    RetriesExhausted,
    TokenSource,
    Transport,
    UrllibTransport,
)
from ct_dataplane.bridge.fga import RELATION, FgaError, OrgTupleSync, TupleKey
from ct_dataplane.bridge.fixture import hashed_props
from ct_dataplane.bridge.mapping import (
    BRIDGED_OBJECT_TABLES,
    FGA_TYPE_OF,
    LINKS,
    ORG_TUPLE_FGA_TYPES,
    WRITE_BACK,
    LinkSpec,
    MappingError,
    hashed_names,
    hold_back_fields,
    link_op,
    object_op,
)
from ct_dataplane.bridge.provenance import pascal_case
from ct_dataplane.bridge.reader import OntAccessError, OntReader
from ct_dataplane.bridge.reconcile import (
    OfRows,
    OntSource,
    PgOfRows,
    ReconcileAccessError,
    Report,
    TypeReport,
    reconcile,
)
from ct_dataplane.db import MissingAppLoginError, settings

OK: Final[int] = 0
NOT_CLEAN: Final[int] = 1
USAGE: Final[int] = 2
REFUSED: Final[int] = 3
INTEGRITY: Final[int] = 4
AUTH: Final[int] = 5

DEFAULT_BATCH: Final[int] = 1000
NEVER_SHOWN: Final[frozenset[str]] = frozenset({"Employee", "Email"})
HELD_KEYS_SHOWN: Final[int] = 20
LINK_BY_NAME: Final[Mapping[str, LinkSpec]] = {spec.name: spec for spec in LINKS}


class BridgeFailure(Exception):
    """A stop with an exit code. The message names variables and codes, never a value."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class BridgeConfig:
    """Settings of one run (spec 2.2). Secrets are excluded from the repr."""

    env: Mapping[str, str] = field(repr=False)
    api_base: str
    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    openfga_url: str
    store_id: str
    of_host: str
    of_port: int
    of_db: str
    of_user: str
    of_password: str = field(repr=False)
    tenant: str
    batch_size: int


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name) or str(default)
    try:
        return int(raw)
    except ValueError:
        raise BridgeFailure(USAGE, f"{name} must be a whole number") from None


def load_config(env: Mapping[str, str], *, batch_size: int | None = None) -> BridgeConfig:
    """The run's settings from the environment. A missing value names the variable only."""

    def required(name: str) -> str:
        found = env.get(name, "")
        if not found:
            raise BridgeFailure(USAGE, f"{name} is not set (see .env.example)")
        return found

    def optional(name: str, default: str) -> str:
        return env.get(name) or default

    size = batch_size if batch_size is not None else _int(env, "BRIDGE_BATCH_SIZE", DEFAULT_BATCH)
    if not 1 <= size <= ROUTE_MAX_OPS:
        raise BridgeFailure(USAGE, f"the batch size must be 1..{ROUTE_MAX_OPS}")
    required("PG_APP_PASSWORD")
    keycloak = optional("KEYCLOAK_URL", "http://localhost:8180").rstrip("/")
    realm = optional("KEYCLOAK_REALM", "openfoundry")
    return BridgeConfig(
        env=env,
        api_base=f"http://localhost:{_int(env, 'API_PORT', 4000)}",
        token_url=f"{keycloak}/auth/realms/{realm}/protocol/openid-connect/token",
        client_id=optional("CT_BRIDGE_CLIENT_ID", "ct-bridge"),
        client_secret=required("CT_BRIDGE_CLIENT_SECRET"),
        openfga_url=optional("OPENFGA_URL", "http://localhost:8280").rstrip("/"),
        store_id=required("OPENFGA_STORE_ID"),
        of_host=optional("POSTGRES_HOST", "127.0.0.1"),
        of_port=_int(env, "POSTGRES_PORT", 5433),
        of_db=optional("POSTGRES_DB", "openfoundry"),
        of_user=optional("CT_RECONCILE_USER", "ct_reconcile"),
        of_password=required("CT_RECONCILE_PASSWORD"),
        tenant=optional("CT_TENANT", "ct"),
        batch_size=size,
    )


@dataclass(frozen=True)
class Options:
    check: bool = False
    reconcile: bool = True
    ont_wins: bool = False
    show_keys: bool = False


@dataclass(frozen=True)
class Deps:
    """What a run reads and writes through. The CLI opens the real ones; tests pass fakes."""

    transport: Transport
    reader: OntSource
    of: OfRows
    sleep: Callable[[float], object] = time.sleep
    rng: random.Random = field(default_factory=lambda: random.Random())  # noqa: S311 - jitter only
    run_id: str | None = None


class _Opener(Protocol):
    def __call__(self, cfg: BridgeConfig) -> AbstractContextManager[Deps]: ...


@contextmanager
def _open_real(cfg: BridgeConfig) -> Iterator[Deps]:
    with OntReader.open(cfg.env) as reader:
        of = PgOfRows.connect(
            host=cfg.of_host,
            port=cfg.of_port,
            dbname=cfg.of_db,
            user=cfg.of_user,
            password=cfg.of_password,
            tenant=cfg.tenant,
        )
        try:
            yield Deps(transport=UrllibTransport(), reader=reader, of=of, sleep=time.sleep)
        finally:
            of.close()


@dataclass
class Totals:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    link_created: int = 0
    link_updated: int = 0
    link_unchanged: int = 0
    tuples_written: int = 0
    tuples_deleted: int = 0
    minted: int = 0
    failed: int = 0
    sent_ops: int = 0


def describe_issue(
    ops: Sequence[Mapping[str, object]],
    index: int,
    code: str,
    field: str | None,
    show_keys: bool,
) -> str:
    """One refused operation, by its index in the batch: type, field and code (spec 2.5).

    An index outside the batch (the route uses -1 for batch-level problems) is named as such.
    """
    if not 0 <= index < len(ops):
        text = f"index {index} (batch-level): {code}"
        return f"{text} {field}" if field else text
    op = ops[index]
    where = str(op.get("type") or op.get("linkType") or "?")
    text = f"index {index}: {where}" + (f".{field}" if field else "") + f" {code}"
    key = _shown_key(op) if show_keys else None
    return f"{text} key {key}" if key else text


def _shown_key(op: Mapping[str, object]) -> str | None:
    if op.get("op") == "upsertObject":
        if op.get("type") in NEVER_SHOWN or not isinstance(op.get("id"), str):
            return None
        return str(op["id"])
    spec = LINK_BY_NAME.get(str(op.get("linkType")))
    if spec is None or {spec.from_type, spec.to_type} & NEVER_SHOWN:
        return None
    return f"{op.get('from')}->{op.get('to')}"


def _types_of(ops: Sequence[Mapping[str, object]]) -> list[str]:
    seen: dict[str, None] = {}
    for op in ops:
        seen[str(op.get("type") or op.get("linkType"))] = None
    return list(seen)


def describe_refusal(batch: Batch, refused: BatchRefused, show_keys: bool) -> list[str]:
    head = (
        f"batch {batch.batch_id}: {len(batch.ops)} ops ({', '.join(_types_of(batch.ops))}) "
        f"refused: HTTP {refused.status} {refused.code}"
    )
    return [head] + [
        describe_issue(batch.ops, index, code, field, show_keys)
        for index, code, field in refused.issues
    ]


def _post(
    client: BulkClient,
    batch: Batch,
    totals: Totals,
    show_keys: bool,
    err: TextIO,
    *,
    objects: bool,
) -> None:
    try:
        result = client.post(batch)
    except BatchRefused as refused:
        for line in describe_refusal(batch, refused, show_keys):
            err.write(line + "\n")
        raise BridgeFailure(REFUSED, "stopped: the refused batch wrote nothing") from None
    if objects:
        totals.created += result.objects.created
        totals.updated += result.objects.updated
        totals.unchanged += result.objects.unchanged
    else:
        totals.link_created += result.links.created
        totals.link_updated += result.links.updated
        totals.link_unchanged += result.links.unchanged
    totals.minted += result.tuples_minted
    totals.failed += result.tuples_failed
    totals.sent_ops += len(batch.ops)


def _seconds(start: float, now: float) -> float:
    return round(now - start, 1)


def run_bridge(cfg: BridgeConfig, opts: Options, deps: Deps, out: TextIO, err: TextIO) -> int:
    """One run: sync (unless --check), then reconcile. Returns the exit code of spec 2.10."""
    run_id = deps.run_id or new_run_id()
    started = time.monotonic()
    timings: dict[str, float] = {}
    totals = Totals()
    held: list[tuple[str, str]] = []
    seen_orgs: set[str] = set()
    desired: set[TupleKey] = set()
    fga = OrgTupleSync(
        cfg.openfga_url, cfg.store_id, deps.transport, rng=deps.rng, sleep=deps.sleep
    )

    if not opts.check:
        tokens = TokenSource(cfg.token_url, cfg.client_id, cfg.client_secret, deps.transport)
        tokens.get()  # a refused token stops the run before anything is read (exit 5)
        client = BulkClient(cfg.api_base, tokens, deps.transport, rng=deps.rng, sleep=deps.sleep)
        mark = time.monotonic()
        pre: dict[str, Mapping[str, Mapping[str, object]]] = {}
        batcher = Batcher(run_id, OBJECT_PHASE, max_ops=cfg.batch_size)
        for table in BRIDGED_OBJECT_TABLES:
            type_name = pascal_case(table)
            # Read just before this type is sent, so an action made during the run is seen (best
            # effort until the route offers a conditional upsert). Every hashed property, not only
            # the write-back ones: an action is detected by the hash of the open-foundry values.
            if type_name in WRITE_BACK and not opts.ont_wins:
                pre[type_name] = deps.of.objects(type_name, hashed_names(type_name))
            for row in deps.reader.objects(table):
                key = str(row["id"])
                op = object_op(type_name, row)  # exit 4 on an integrity problem
                if type_name != "Organization":
                    org = str(row["org_id"])
                    seen_orgs.add(org)
                    desired.add(
                        (f"organization:{org}", RELATION, f"{FGA_TYPE_OF[type_name]}:{key}")
                    )
                fields = hold_back_fields(
                    type_name,
                    key,
                    hashed_props(table, row),
                    str(row["_ont_hash"]),
                    pre.get(type_name, {}).get(key),
                )
                if fields:
                    held.append((type_name, key))
                    continue
                closed = batcher.add(op)
                if closed is not None:
                    _post(client, closed, totals, opts.show_keys, err, objects=True)
        last = batcher.flush()
        if last is not None:
            _post(client, last, totals, opts.show_keys, err, objects=True)
        timings["objects"] = _seconds(mark, time.monotonic())

        mark = time.monotonic()
        links = Batcher(run_id, LINK_PHASE, max_ops=cfg.batch_size)
        for spec in LINKS:
            for from_id, to_id in deps.reader.links(spec.table, spec.column):
                closed = links.add(link_op(spec, from_id, to_id))
                if closed is not None:
                    _post(client, closed, totals, opts.show_keys, err, objects=False)
        last = links.flush()
        if last is not None:
            _post(client, last, totals, opts.show_keys, err, objects=False)
        timings["links"] = _seconds(mark, time.monotonic())

        mark = time.monotonic()
        orgs = set(deps.reader.organizations()) | seen_orgs
        existing = fga.existing(orgs, ORG_TUPLE_FGA_TYPES)
        totals.tuples_written, totals.tuples_deleted = fga.converge(desired, existing)
        timings["tuples"] = _seconds(mark, time.monotonic())

        out.write(
            f"bridge {run_id}: objects created={totals.created} updated={totals.updated} "
            f"unchanged={totals.unchanged} held_back={len(held)}\n"
        )
        out.write(
            f"bridge links: created={totals.link_created} updated={totals.link_updated} "
            f"unchanged={totals.link_unchanged}\n"
        )
        out.write(
            f"bridge tuples: written={totals.tuples_written} deleted={totals.tuples_deleted}\n"
        )
        _write_held(held, err)
        if totals.minted or totals.failed:
            err.write(
                f"warning: the route minted {totals.minted} and failed {totals.failed} tuples "
                "(the bridge expects none: no link type maps to a tuple relation, spec 1.4)\n"
            )

    report: Report | None = None
    if opts.check or opts.reconcile:
        mark = time.monotonic()
        report = reconcile(deps.reader, deps.of, fga)
        timings["reconcile"] = _seconds(mark, time.monotonic())
        for line in reconcile_lines(report):
            out.write(line + "\n")

    total = _seconds(started, time.monotonic())
    ops_seconds = timings.get("objects", 0.0) + timings.get("links", 0.0)
    rate = int(totals.sent_ops / ops_seconds) if ops_seconds > 0 else 0
    if not opts.check:
        parts = " ".join(
            f"{name}={timings.get(name, 0.0)}" for name in ("read", "objects", "links", "tuples")
        )
        out.write(
            f"bridge seconds: {parts} reconcile={timings.get('reconcile', 0.0)} "
            f"total={total} ops_per_second={rate}\n"
        )
    return NOT_CLEAN if report is not None and not report.clean else OK


def _write_held(held: list[tuple[str, str]], err: TextIO) -> None:
    if not held:
        return
    counts: dict[str, int] = {}
    for type_name, _ in held:
        counts[type_name] = counts.get(type_name, 0) + 1
    breakdown = ", ".join(f"{name}={count}" for name, count in counts.items())
    err.write(
        f"warning: held back {len(held)} row(s) ({breakdown}): an action changed a write-back "
        "value in open-foundry; --ont-wins overrides\n"
    )
    keys = ", ".join(key for _, key in held[:HELD_KEYS_SHOWN])
    err.write(f"held keys: {keys}\n")


def _sum(reports: Sequence[TypeReport], field_name: str) -> int:
    return sum(int(getattr(report, field_name)) for report in reports)


def reconcile_lines(report: Report) -> list[str]:
    """The reconciliation summary, and one line per failing type, link or tuple set."""
    fields = (
        "missing",
        "orphaned",
        "soft_deleted",
        "hash_mismatch",
        "value_drift",
        "pending_write_back",
        "held_back",
    )
    sums = " ".join(f"{name}={_sum(report.types, name)}" for name in fields)
    status = "clean" if report.clean else "not clean"
    lines = [
        f"reconcile: {status} types={len(report.types)} links={len(report.links)} {sums} "
        f"tuples_missing={report.tuples.missing} tuples_extra={report.tuples.extra}"
    ]
    if report.clean:
        return lines
    for item in report.types:
        if (
            item.missing
            or item.orphaned
            or item.soft_deleted
            or item.hash_mismatch
            or item.value_drift
        ):
            lines.append(
                f"  {item.name}: ont={item.ont} of_live={item.of_live} missing={item.missing} "
                f"orphaned={item.orphaned} soft_deleted={item.soft_deleted} "
                f"hash_mismatch={item.hash_mismatch} value_drift={item.value_drift}"
            )
    for link in report.links:
        if link.missing or link.orphaned:
            lines.append(
                f"  link {link.name}: ont={link.ont} of_live={link.of_live} "
                f"missing={link.missing} orphaned={link.orphaned}"
            )
    tuples = report.tuples
    if tuples.missing or tuples.extra:
        lines.append(
            f"  tuples: desired={tuples.desired} existing={tuples.existing} "
            f"missing={tuples.missing} extra={tuples.extra}"
        )
    return lines


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ct_dataplane.bridge.run",
        description="Sync ont to open-foundry, write the org tuples, then reconcile.",
    )
    parser.add_argument("--check", action="store_true", help="reconcile only: no write, no token")
    parser.add_argument("--no-reconcile", action="store_true", help="skip the reconciliation")
    parser.add_argument(
        "--ont-wins", action="store_true", help="send held-back rows too (overrides the hold)"
    )
    parser.add_argument(
        "--batch-size", type=int, default=None, help="operations per batch (1..1000)"
    )
    parser.add_argument(
        "--show-keys",
        action="store_true",
        help="print keys of refused operations (not Employee/Email)",
    )
    return parser


def _failure(exc: Exception) -> tuple[int, str]:
    """The exit code and the message of an error that ends the run. No value is in any message."""
    if isinstance(exc, AuthFailure):
        if exc.status == 403:
            return AUTH, (
                "ct-bridge is refused by the bulk route: check BULK_UPSERT_CLIENT_IDS, "
                "BULK_UPSERT_TENANTS and the bridge role"
            )
        return (
            AUTH,
            f"authentication refused (HTTP {exc.status}): check CT_BRIDGE_CLIENT_ID and the secret",
        )
    if isinstance(exc, ConfigError):
        return (
            USAGE,
            "the bulk route is not mounted (HTTP 404): BULK_UPSERT_* is unset in api-gateway",
        )
    if isinstance(exc, MappingError):
        return INTEGRITY, f"an ont row cannot be sent: {exc}"
    if isinstance(exc, (MissingAppLoginError, OntAccessError, ReconcileAccessError)):
        return USAGE, str(exc)
    if isinstance(exc, (RetriesExhausted, BadResponse, FgaError)):
        return REFUSED, str(exc)
    if isinstance(exc, psycopg.Error):
        return (
            USAGE,
            f"a database read failed ({type(exc).__name__}): check the ont and open-foundry logins",
        )
    return REFUSED, f"cannot reach a service ({type(exc).__name__})"


def main(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    open_deps: _Opener | None = None,
) -> int:
    """The CLI. Returns the exit code of spec 2.10 and never prints a secret."""
    out_stream: TextIO = out if out is not None else sys.stdout
    err_stream: TextIO = err if err is not None else sys.stderr
    try:
        args = _parser().parse_args(list(argv))
    except SystemExit as exit_request:
        code = exit_request.code
        return code if isinstance(code, int) else USAGE
    try:
        if args.check and args.no_reconcile:
            raise BridgeFailure(USAGE, "--check always reconciles: drop --no-reconcile")
        values = dict(env) if env is not None else dict(settings())
        cfg = load_config(values, batch_size=args.batch_size)
        opts = Options(
            check=args.check,
            reconcile=not args.no_reconcile,
            ont_wins=args.ont_wins,
            show_keys=args.show_keys,
        )
        opener = open_deps or _open_real
        with opener(cfg) as deps:
            return run_bridge(cfg, opts, deps, out_stream, err_stream)
    except BridgeFailure as failure:
        err_stream.write(f"bridge: {failure.message}\n")
        return failure.code
    except (
        AuthFailure,
        ConfigError,
        MappingError,
        MissingAppLoginError,
        OntAccessError,
        ReconcileAccessError,
        RetriesExhausted,
        BadResponse,
        FgaError,
        psycopg.Error,
        OSError,
    ) as failure:
        code, message = _failure(failure)
        err_stream.write(f"bridge: {message}\n")
        return code
    except Exception as failure:  # exit 1 means drift: a crash must not look like it
        err_stream.write(f"bridge: unexpected {type(failure).__name__}\n")
        return REFUSED


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
