"""Connector driver for the knowledge layer (PHASE_8_PLAN task 8.6, D1 and D6).

The Phase 1 connectors read the enterprise corpus under data/raw/enterprise: documents (docs/),
local files (files/), tables (tables/, CSV only), postgres_cdc (db/changes.jsonl), SharePoint (a
mock Graph delta feed under sharepoint/delta/) and S3 (the bucket objects under enterprise/).

A Phase 1 connector takes one ACL per instance. The corpus gives every location its own principals
in acl.jsonl, so LocationAclConnector gives each envelope the sidecar ACL for its location and the
source URI the sidecar uses (for example files/txt/... or docs/...). A location the sidecar does not
name is dead-lettered, never stored with an empty or guessed ACL (rule 6), and the pipeline purges
any copy kl still holds of it, so an ACL removed from the sidecar is never kept at its old value.

Every run reads the whole corpus again (no saved cursor). Otherwise a changed ACL on an unchanged
file would never reach raw.location_acl. Unchanged content is a duplicate for raw.accept_version,
and the Docling output is cached (convert.py), so the rerun is cheap.
"""

from __future__ import annotations

import json
import random
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from ct_dataplane.connector import Connector, Item, ReadResult, RecordError
from ct_dataplane.connectors.documents import Converter, DocumentsConnector
from ct_dataplane.connectors.local_files import LocalFilesConnector
from ct_dataplane.connectors.postgres_cdc import PostgresCdcConnector
from ct_dataplane.connectors.rest_api import Transport
from ct_dataplane.connectors.s3 import ObjectStore, S3Connector
from ct_dataplane.connectors.sharepoint import SharepointConnector
from ct_dataplane.connectors.tabular import TabularConnector
from ct_dataplane.cursor import InMemoryCursorStore
from ct_dataplane.dead_letter import DeadLetterSink
from ct_dataplane.envelope import Envelope
from ct_dataplane.runner import EnvelopeSink, RunSummary, run_incremental

REPO_ROOT = Path(__file__).resolve().parents[4]
CORPUS_ROOT = REPO_ROOT / "data/raw/enterprise"
ACL_PATH = CORPUS_ROOT / "acl.jsonl"
SHAREPOINT_START = "https://graph.microsoft.com/v1.0/drives/ct-mock/root/delta"
GRAPH_HOST = "graph.microsoft.com"
GRAPH_ADDRESS = ("52.96.0.10",)  # a public address for the mock Graph host (SSRF guard)
PLACEHOLDER_ACL = ("system:corpus",)  # every connector needs an ACL; the sidecar replaces it
CDC_TABLE = "supplier_note"
CDC_KEY = "id"
ATTEMPTS = 3
BASE_SECONDS = 0.1
CAP_SECONDS = 1.0
DEAD_STREAM_SUFFIX = " stream"

AclKey = tuple[str, str]


def load_location_acl(path: Path = ACL_PATH) -> dict[AclKey, tuple[str, ...]]:
    """The corpus ACL sidecar: (source_system, source_uri) to principals."""
    acl: dict[AclKey, tuple[str, ...]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        acl[(str(row["source_system"]), str(row["source_uri"]))] = tuple(
            str(principal) for principal in row["principals"]
        )
    return acl


class LocationAclConnector:
    """Wraps one Phase 1 connector: sidecar ACL and URI prefix per envelope, dead keys kept."""

    def __init__(
        self, inner: Connector, *, acl: Mapping[AclKey, tuple[str, ...]], prefix: str = ""
    ) -> None:
        self.name = inner.name
        self._inner = inner
        self._acl = acl
        self._prefix = prefix
        self.dead_keys: set[AclKey] = set()  # read failures: kept in kl until a clean read
        self.no_acl_keys: set[AclKey] = set()  # read, but the sidecar names no ACL: purged
        self.failed = False

    def discover(self) -> Iterable[str]:
        return list(self._inner.discover())

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        try:
            for item in self._inner.read_incremental(cursor):
                yield self._map(item)
        except Exception:
            self.failed = True
            raise

    def _map(self, item: Item) -> Item:
        if isinstance(item, RecordError):
            uri = self._prefix + item.source_uri
            self.dead_keys.add((self.name, uri))
            return RecordError(source_uri=uri, error=item.error, cursor=item.cursor)
        uri = self._prefix + item.envelope.source_uri
        principals = self._acl.get((self.name, uri))
        if principals is None:
            # Fail closed: the location exists but no ACL source grants it any more. It is
            # dead-lettered here and purged from kl, never kept under the ACL it had before.
            self.no_acl_keys.add((self.name, uri))
            return RecordError(
                source_uri=uri,
                error="no ACL for this location in acl.jsonl; the ACL cannot be kept",
                cursor=item.cursor,
            )
        envelope = replace(item.envelope, source_uri=uri, acl_principals=principals)
        return ReadResult(envelope=envelope, cursor=item.cursor)


def _delta_transport(delta: Path) -> Transport:
    """Serves the mock Graph delta pages: $skiptoken=N is page-000N.json; no token is page 1."""

    def read(url: str) -> bytes:
        index = 1
        for name, value in parse_qsl(urlsplit(url).query):
            if name == "$skiptoken":
                try:
                    index = int(value)
                except ValueError as exc:
                    raise OSError("delta token is not a page number") from exc
        page = delta / f"page-{index:04d}.json"
        if not page.is_file():
            raise OSError(f"no delta page {index}")
        return page.read_bytes()

    return read


def _graph_resolver(host: str) -> list[str]:
    if host != GRAPH_HOST:
        raise OSError(f"the corpus has no address for {host}")
    return list(GRAPH_ADDRESS)


def build_connectors(
    root: Path,
    *,
    load_id: str,
    ingested_at: datetime,
    store: ObjectStore,
    converter: Converter,
    acl: Mapping[AclKey, tuple[str, ...]],
) -> list[LocationAclConnector]:
    """One wrapped Phase 1 connector per source type, reading the corpus under root."""
    common: dict[str, Any] = {"load_id": load_id, "ingested_at": ingested_at}
    inner: list[tuple[Connector, str]] = [
        (
            DocumentsConnector(
                root / "docs", converter=converter, acl_principals=PLACEHOLDER_ACL, **common
            ),
            "docs/",
        ),
        (LocalFilesConnector(root / "files", acl_principals=PLACEHOLDER_ACL, **common), "files/"),
        (TabularConnector(root / "tables", acl_principals=PLACEHOLDER_ACL, **common), "tables/"),
        (
            PostgresCdcConnector(
                root / "db/changes.jsonl",
                table=CDC_TABLE,
                primary_key=CDC_KEY,
                acl_principals=PLACEHOLDER_ACL,
                **common,
            ),
            "",
        ),
        (
            SharepointConnector(
                SHAREPOINT_START,
                resolve=_graph_resolver,
                transport=_delta_transport(root / "sharepoint/delta"),
                graph_host=GRAPH_HOST,
                **common,
            ),
            "",
        ),
        (S3Connector(store, acl_principals=PLACEHOLDER_ACL, **common), ""),
    ]
    return [LocationAclConnector(connector, acl=acl, prefix=prefix) for connector, prefix in inner]


@dataclass(frozen=True)
class PassResult:
    """What one full read produced: every envelope, the run summaries, the failed sources, the
    locations whose read failed (dead-lettered, never purged) and the locations read with no ACL in
    the sidecar (dead-lettered and purged: their old ACL is not kept)."""

    envelopes: tuple[Envelope, ...]
    summaries: dict[str, RunSummary] = field(default_factory=dict)
    failed_systems: frozenset[str] = frozenset()
    dead_keys: frozenset[AclKey] = frozenset()
    no_acl_keys: frozenset[AclKey] = frozenset()


class _Recording:
    """An envelope sink that keeps every envelope it is given, then passes it on."""

    def __init__(self, sink: EnvelopeSink, seen: list[Envelope]) -> None:
        self._sink = sink
        self._seen = seen

    def accept(self, envelope: Envelope) -> bool:
        self._seen.append(envelope)
        return self._sink.accept(envelope)


def run_pass(
    connectors: Iterable[LocationAclConnector],
    *,
    load_id: str,
    sink: EnvelopeSink,
    dead_letters: DeadLetterSink,
) -> PassResult:
    """Read every connector from the start, write each envelope through the sink, collect all."""
    seen: list[Envelope] = []
    summaries: dict[str, RunSummary] = {}
    failed: set[str] = set()
    dead: set[AclKey] = set()
    no_acl: set[AclKey] = set()
    recording = _Recording(sink, seen)
    for connector in connectors:
        summaries[connector.name] = run_incremental(
            connector,
            load_id=load_id,
            sink=recording,
            cursors=InMemoryCursorStore(),
            dead_letters=dead_letters,
            attempts=ATTEMPTS,
            base=BASE_SECONDS,
            cap=CAP_SECONDS,
            rng=random.Random(0),  # noqa: S311 - seeded retry jitter, not security
        )
        dead |= connector.dead_keys
        no_acl |= connector.no_acl_keys
        if connector.failed:
            failed.add(connector.name)
    return PassResult(
        envelopes=tuple(seen),
        summaries=summaries,
        failed_systems=frozenset(failed),
        dead_keys=frozenset(dead),
        no_acl_keys=frozenset(no_acl),
    )
