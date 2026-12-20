"""Incremental knowledge pipeline (PHASE_8_PLAN D4, D6, D9, D12; task 8.6).

    python -m ct_knowledge.ingest.pipeline     (make kl-ingest)

One run:
1. Reads the corpus through the Phase 1 connectors (connectors_run) and writes each envelope to raw
   as ct_ingest (raw.accept_version: content, versions, permissions, audit).
2. Works out what changed in kl, as ct_kl_ingest: plan_changes is a pure function of what the
   connectors saw and what kl already holds. New content hashes are parsed, chunked and embedded;
   nothing else is. A location's ACL is the union over its document's locations and is written to
   every chunk (ACL union to chunks). A location that is gone from its source is purged, so is a
   location the ACL sidecar no longer names (fail closed: its old ACL is never kept), and a
   document with no location left is removed with its chunks.
3. Applies the plan in one transaction and bumps kl.data_version once when anything changed. Cache
   rows of older versions are deleted in the same transaction (D9).

A rerun with no change embeds nothing (embed_calls 0) and bumps nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Final

from ct_dataplane.connectors.documents import DoclingConverter
from ct_dataplane.connectors.s3 import Boto3Store
from ct_dataplane.db import REPO_ROOT as DATAPLANE_ROOT
from ct_dataplane.db import app_password, connect_app, settings
from ct_dataplane.dead_letter import SqlDeadLetters
from ct_dataplane.envelope import Envelope
from ct_dataplane.pg import PgExecutor
from ct_dataplane.sinks import SqlEnvelopeSink
from ct_knowledge.ingest import chunk as chunk_mod
from ct_knowledge.ingest import convert as convert_mod
from ct_knowledge.ingest import dedup, embed, link
from ct_knowledge.ingest import parse as parse_mod
from ct_knowledge.ingest.connectors_run import (
    CORPUS_ROOT,
    AclKey,
    PassResult,
    build_connectors,
    load_location_acl,
    run_pass,
)
from ct_knowledge.ingest.link import KeyIndex

S3_PREFIX: Final = "enterprise/"
CACHE_DIR: Final = DATAPLANE_ROOT / "data/work/kl/convert_cache"
DEFAULT_MODEL_DIR: Final = DATAPLANE_ROOT / "data/work/models/hf"
TABLE_SUFFIXES: Final = frozenset({".eml", ".csv"})
NO_DATE: Final = ""


@dataclass(frozen=True)
class Content:
    """One content hash as kl stores it: its type, the system that first gave it, its parse."""

    content_hash: str
    mime_type: str
    source_system: str
    parsed: parse_mod.Parsed


@dataclass(frozen=True)
class Observed:
    """What the connectors saw in this run. purge_systems are the systems whose full read finished.
    keep holds the locations never purged: their read failed, or kl could not read their content.
    revoked holds the locations read with no ACL in the sidecar: always purged (fail closed), so kl
    never serves them under the ACL they had before."""

    contents: Mapping[str, Content]
    locations: Mapping[AclKey, tuple[str, frozenset[str]]]
    purge_systems: frozenset[str]
    keep: frozenset[AclKey]
    skipped: int = 0
    revoked: frozenset[AclKey] = frozenset()


@dataclass(frozen=True)
class Existing:
    """What kl holds before the run: document flags by hash, and every location with its ACL."""

    documents: Mapping[str, tuple[bool, str | None]]
    locations: Mapping[AclKey, tuple[str, frozenset[str]]]


@dataclass(frozen=True)
class Plan:
    """The writes that bring kl to what was observed. Empty when nothing changed."""

    new_docs: tuple[Content, ...]
    flags: Mapping[str, tuple[bool, str | None]]
    flag_changes: frozenset[str]
    union: Mapping[str, tuple[str, ...]]
    union_changes: frozenset[str]
    upserts: Mapping[AclKey, tuple[str, frozenset[str]]]
    deletes: tuple[AclKey, ...]
    orphans: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return bool(
            self.new_docs
            or self.flag_changes
            or self.upserts
            or self.deletes
            or self.union_changes
            or self.orphans
        )


@dataclass(frozen=True)
class Prepared:
    """Chunks and vectors for the new documents, with the embedding counts."""

    chunks: Mapping[str, list[chunk_mod.Chunk]]
    vectors: Mapping[str, list[list[float]]]
    embed_calls: int
    cache_hits: int

    @property
    def chunk_count(self) -> int:
        return sum(len(chunks) for chunks in self.chunks.values())


@dataclass(frozen=True)
class Applied:
    new_documents: int
    new_chunks: int
    locations_upserted: int
    locations_deleted: int
    documents_purged: int
    data_version_before: int
    data_version_after: int
    changed: bool


@dataclass(frozen=True)
class IngestReport:
    raw_new: int
    raw_duplicate: int
    dead_lettered: int
    skipped: int
    documents_new: int
    chunks_new: int
    embed_calls: int
    cache_hits: int
    locations_upserted: int
    locations_purged: int
    documents_purged: int
    changed: bool
    data_version_before: int
    data_version_after: int
    seconds: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


# Parse -----------------------------------------------------------------------------------------


def _table_parse(payload: Mapping[str, object]) -> parse_mod.Parsed:
    columns = payload.get("columns")
    rows = payload.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list):
        raise ValueError("a table payload has columns and rows")
    records = tuple(
        "; ".join(f"{column}: {row.get(column, '')}" for column in columns)
        for row in rows
        if isinstance(row, dict)
    )
    return parse_mod.Parsed(
        title="",
        doc_id=None,
        kind="table",
        status="unknown",
        day=None,
        keys=(),
        text="\n".join(records),
        records=records,
    )


def _sharepoint_parse(envelope: Envelope, root: Path) -> parse_mod.Parsed | None:
    """SharePoint carries item metadata only; the body is the tree file of the item's folder."""
    payload = envelope.payload or {}
    parent = payload.get("parentReference")
    path = parent.get("path") if isinstance(parent, dict) else None
    folder = str(path).rsplit("/", 1)[-1] if path else ""
    item_id = envelope.source_uri.split("/", 1)[-1]
    source = root / "sharepoint" / "tree" / folder / f"{item_id}.md"
    if not folder or not source.is_file():
        return None
    return parse_mod.parse_file(source.read_bytes(), ".md")


def parse_content(envelope: Envelope, root: Path) -> parse_mod.Parsed | None:
    """The parse of one envelope's content, or None when kl has no text for it."""
    payload = envelope.payload
    system = envelope.source_system
    if system == "sharepoint":
        return _sharepoint_parse(envelope, root)
    if payload is None:
        return None
    if system == "postgres_cdc":
        return parse_mod.parse_change(dict(payload))
    if system == "tabular":
        return _table_parse(payload)
    text = payload.get("text")
    if not isinstance(text, str):
        return None
    suffix = PurePosixPath(envelope.source_uri).suffix.lower()
    if suffix in TABLE_SUFFIXES:
        return parse_mod.parse_file(text.encode("utf-8"), suffix)
    return parse_mod.parse_file(text.encode("utf-8"), ".md")


def build_observed(result: PassResult, root: Path) -> Observed:
    """Contents and locations from one full read. Each content is parsed once (by its hash)."""
    contents: dict[str, Content] = {}
    locations: dict[AclKey, tuple[str, frozenset[str]]] = {}
    keep: set[AclKey] = set(result.dead_keys)
    skipped = 0
    for envelope in result.envelopes:
        key = (envelope.source_system, envelope.source_uri)
        digest = envelope.content_hash
        if digest not in contents:
            parsed = parse_content(envelope, root)
            if parsed is None:
                keep.add(key)
                skipped += 1
                continue
            contents[digest] = Content(digest, envelope.mime_type, envelope.source_system, parsed)
        locations[key] = (digest, frozenset(envelope.acl_principals))
    purge = frozenset(result.summaries) - result.failed_systems
    return Observed(
        contents=contents,
        locations=locations,
        purge_systems=purge,
        keep=frozenset(keep - result.no_acl_keys),
        skipped=skipped,
        revoked=result.no_acl_keys,
    )


def chunks_for(parsed: parse_mod.Parsed) -> list[chunk_mod.Chunk]:
    """Table records are one chunk each; prose is windows of about 400 tokens (chunk.py)."""
    if parsed.records:
        return chunk_mod.chunk_records(list(parsed.records))
    return chunk_mod.chunk_text(parsed.text)


# Read and plan --------------------------------------------------------------------------------


def read_existing(conn: Any) -> tuple[Existing, int]:
    """Documents, locations and the current data version, read with the ingest role."""
    with conn.cursor() as cur:
        cur.execute("SELECT content_hash, canonical, near_group_id FROM kl.document")
        documents = {str(h): (bool(c), None if n is None else str(n)) for h, c, n in cur.fetchall()}
        cur.execute(
            "SELECT source_system, source_uri, content_hash, principals FROM kl.doc_location"
        )
        locations = {
            (str(s), str(u)): (str(h), frozenset(str(p) for p in principals))
            for s, u, h, principals in cur.fetchall()
        }
        cur.execute("SELECT version FROM kl.data_version WHERE id = 1")
        row = cur.fetchone()
    return Existing(documents=documents, locations=locations), int(row[0]) if row else 0


def _groups(observed: Observed) -> tuple[dict[str, tuple[bool, str | None]], dict[str, str]]:
    texts = {digest: content.parsed.text for digest, content in observed.contents.items()}
    groups = dedup.near_groups(texts) if texts else {}
    members: dict[str, list[dedup.Member]] = {}
    for digest, group in groups.items():
        parsed = observed.contents[digest].parsed
        members.setdefault(group, []).append(
            dedup.Member(key=digest, status=parsed.status, day=parsed.day or NO_DATE)
        )
    flags: dict[str, tuple[bool, str | None]] = {}
    for digest in observed.contents:
        group = groups[digest]
        if len(members[group]) < 2:
            flags[digest] = (True, None)
        else:
            flags[digest] = (digest == dedup.canonical_key(members[group]), group)
    return flags, groups


def plan_changes(observed: Observed, existing: Existing) -> Plan:
    """The writes that bring kl to the observed state. Pure: no database, no model."""
    deleted = tuple(
        sorted(
            key
            for key in existing.locations
            if key not in observed.locations
            and (
                key in observed.revoked
                or (key[0] in observed.purge_systems and key not in observed.keep)
            )
        )
    )
    final: dict[AclKey, tuple[str, frozenset[str]]] = {
        key: value for key, value in existing.locations.items() if key not in deleted
    }
    final.update(observed.locations)
    upserts = {
        key: value
        for key, value in observed.locations.items()
        if existing.locations.get(key) != value
    }
    flags, _ = _groups(observed)
    union_sets: dict[str, set[str]] = {}
    for digest, principals in final.values():
        union_sets.setdefault(digest, set()).update(principals)
    union = {digest: tuple(sorted(principals)) for digest, principals in union_sets.items()}
    existing_union: dict[str, set[str]] = {}
    for digest, principals in existing.locations.values():
        existing_union.setdefault(digest, set()).update(principals)
    union_changes = frozenset(
        digest
        for digest in existing.documents
        if digest in union and union[digest] != tuple(sorted(existing_union.get(digest, set())))
    )
    return Plan(
        new_docs=tuple(
            content
            for digest, content in observed.contents.items()
            if digest not in existing.documents
        ),
        flags=flags,
        flag_changes=frozenset(
            digest
            for digest, flag in flags.items()
            if digest in existing.documents and existing.documents[digest] != flag
        ),
        union=union,
        union_changes=union_changes,
        upserts=upserts,
        deletes=deleted,
        orphans=tuple(sorted(digest for digest in existing.documents if digest not in union_sets)),
    )


# Embed and apply ------------------------------------------------------------------------------


def prepare(plan: Plan, embedder: embed.Embedder, cache: embed.EmbeddingCache) -> Prepared:
    """Chunk and embed the new documents only. Cached chunk text is not embedded again."""
    chunks = {content.content_hash: chunks_for(content.parsed) for content in plan.new_docs}
    ordered = [(digest, chunk) for digest, items in chunks.items() for chunk in items]
    result = embed.embed_texts([chunk.text for _, chunk in ordered], embedder, cache)
    vectors: dict[str, list[list[float]]] = {digest: [] for digest in chunks}
    for (digest, _), vector in zip(ordered, result.vectors, strict=True):
        vectors[digest].append(vector)
    return Prepared(
        chunks=chunks,
        vectors=vectors,
        embed_calls=result.embed_calls,
        cache_hits=result.cache_hits,
    )


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def _current_version(cur: Any) -> int:
    cur.execute("SELECT version FROM kl.data_version WHERE id = 1")
    row = cur.fetchone()
    return int(row[0]) if row else 0


def apply_plan(conn: Any, plan: Plan, prepared: Prepared, index: KeyIndex) -> Applied:
    """Write the plan. The caller opens the transaction; nothing here commits."""
    with conn.cursor() as cur:
        before = _current_version(cur)
        for content in plan.new_docs:
            canonical, group = plan.flags[content.content_hash]
            cur.execute(
                "INSERT INTO kl.document (content_hash, canonical, status, title, mime_type, "
                "source_system, near_group_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    content.content_hash,
                    canonical,
                    content.parsed.status,
                    content.parsed.title or None,
                    content.mime_type,
                    content.source_system,
                    group,
                ),
            )
        for digest in sorted(plan.flag_changes):
            canonical, group = plan.flags[digest]
            cur.execute(
                "UPDATE kl.document SET canonical = %s, near_group_id = %s WHERE content_hash = %s",
                (canonical, group, digest),
            )
            cur.execute(
                "UPDATE kl.chunk SET near_group_id = %s WHERE content_hash = %s", (group, digest)
            )
        for (system, uri), (digest, principals) in sorted(plan.upserts.items()):
            cur.execute(
                "INSERT INTO kl.doc_location (source_system, source_uri, content_hash, principals) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (source_system, source_uri) DO UPDATE SET "
                "content_hash = EXCLUDED.content_hash, principals = EXCLUDED.principals, "
                "seen_at = now()",
                (system, uri, digest, sorted(principals)),
            )
        for system, uri in plan.deletes:
            cur.execute(
                "DELETE FROM kl.doc_location WHERE source_system = %s AND source_uri = %s",
                (system, uri),
            )
        new_chunks = 0
        for content in plan.new_docs:
            digest = content.content_hash
            group = plan.flags[digest][1]
            acl = list(plan.union[digest])
            rows = [
                (
                    digest,
                    item.ord,
                    item.text,
                    _vector_literal(vector),
                    item.numbers_sig,
                    acl,
                    group,
                )
                for item, vector in zip(
                    prepared.chunks[digest], prepared.vectors[digest], strict=True
                )
            ]
            if rows:
                cur.executemany(
                    "INSERT INTO kl.chunk (content_hash, ord, text, embedding, numbers_sig, "
                    "principals, near_group_id) VALUES (%s, %s, %s, %s::vector, %s, %s, %s)",
                    rows,
                )
            new_chunks += len(rows)
            for found in link.link(
                content.parsed.text + " " + " ".join(content.parsed.keys), index
            ):
                cur.execute(
                    "INSERT INTO kl.doc_link (content_hash, object_type, object_key, validated) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (digest, found.object_type, found.object_key, found.validated),
                )
        for digest in sorted(plan.union_changes):
            cur.execute(
                "UPDATE kl.chunk SET principals = %s WHERE content_hash = %s",
                (list(plan.union[digest]), digest),
            )
        if plan.orphans:
            cur.execute(
                "DELETE FROM kl.document WHERE content_hash = ANY(%s)", (list(plan.orphans),)
            )
        after = before
        if plan.changed:
            cur.execute(
                "UPDATE kl.data_version SET version = version + 1 WHERE id = 1 RETURNING version"
            )
            row = cur.fetchone()
            after = int(row[0]) if row else before + 1
            cur.execute("DELETE FROM kl.answer_cache WHERE data_version < %s", (after,))
    return Applied(
        new_documents=len(plan.new_docs),
        new_chunks=new_chunks,
        locations_upserted=len(plan.upserts),
        locations_deleted=len(plan.deletes),
        documents_purged=len(plan.orphans),
        data_version_before=before,
        data_version_after=after,
        changed=plan.changed,
    )


# Orchestration --------------------------------------------------------------------------------


def ingest_once(
    result: PassResult,
    *,
    root: Path,
    kl_conn: Any,
    embedder: embed.Embedder,
    cache: embed.EmbeddingCache,
    index: KeyIndex,
) -> IngestReport:
    """Plan, embed and apply one full read. The caller commits kl_conn."""
    observed = build_observed(result, root)
    existing, _ = read_existing(kl_conn)
    plan = plan_changes(observed, existing)
    prepared = prepare(plan, embedder, cache)
    with kl_conn.transaction():
        applied = apply_plan(kl_conn, plan, prepared, index)
    summaries = list(result.summaries.values())
    return IngestReport(
        raw_new=sum(item.new for item in summaries),
        raw_duplicate=sum(item.duplicate for item in summaries),
        dead_lettered=sum(item.dead_lettered for item in summaries),
        skipped=observed.skipped,
        documents_new=applied.new_documents,
        chunks_new=applied.new_chunks,
        embed_calls=prepared.embed_calls,
        cache_hits=prepared.cache_hits,
        locations_upserted=applied.locations_upserted,
        locations_purged=applied.locations_deleted,
        documents_purged=applied.documents_purged,
        changed=applied.changed,
        data_version_before=applied.data_version_before,
        data_version_after=applied.data_version_after,
    )


def seed_s3(store: Boto3Store, root: Path, prefix: str = S3_PREFIX) -> tuple[int, int]:
    """Upload the corpus s3/ objects whose content differs from the bucket.

    Returns (uploaded, unchanged).
    """
    present = {obj.key: obj.etag for obj in store.listing()}
    uploaded = unchanged = 0
    for path in sorted((root / "s3").rglob("*")):
        if not path.is_file():
            continue
        key = prefix + path.relative_to(root).as_posix()
        data = path.read_bytes()
        if present.get(key) == hashlib.md5(data).hexdigest():  # noqa: S324 - S3 ETag, not security
            unchanged += 1
            continue
        store.put(key, data)
        uploaded += 1
    return uploaded, unchanged


def _s3_store(values: Mapping[str, str]) -> Boto3Store:
    import boto3  # type: ignore[import-untyped]  # boto3 ships no type hints
    from botocore.config import Config  # type: ignore[import-untyped]  # no stubs

    # The target is the local SeaweedFS endpoint with explicit keys. An inherited AWS_PROFILE
    # names a profile this machine does not have, and botocore fails before any call is made.
    os.environ.pop("AWS_PROFILE", None)

    client: Any = boto3.client(
        "s3",
        endpoint_url=values["S3_ENDPOINT"],
        aws_access_key_id=values["S3_ACCESS_KEY"],
        aws_secret_access_key=values["S3_SECRET_KEY"],
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    return Boto3Store(client, bucket=values["S3_BUCKET"], prefix=S3_PREFIX)


def _model_dir(values: Mapping[str, str]) -> Path:
    configured = values.get("KL_MODEL_DIR", "")
    if not configured:
        return DEFAULT_MODEL_DIR
    path = Path(configured)
    return path if path.is_absolute() else DATAPLANE_ROOT / path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ct_knowledge.ingest.pipeline")
    parser.add_argument("--root", type=Path, default=CORPUS_ROOT, help="the corpus folder")
    args = parser.parse_args(argv)
    started = time.perf_counter()
    values = settings()
    app_password(values)  # fail before any work, naming the fix
    now = datetime.now(UTC)
    load_id = f"kl-{now:%Y%m%dT%H%M%SZ}"
    acl = load_location_acl(args.root / "acl.jsonl")
    store = _s3_store(values)
    uploaded, unchanged = seed_s3(store, args.root)
    converter = convert_mod.CachingConverter(DoclingConverter(), CACHE_DIR)
    connectors = build_connectors(
        args.root, load_id=load_id, ingested_at=now, store=store, converter=converter, acl=acl
    )
    with connect_app(values) as raw_conn:
        raw = PgExecutor(raw_conn)  # autocommit: each raw write is its own statement
        raw.execute("SET ROLE ct_ingest")
        result = run_pass(
            connectors,
            load_id=load_id,
            sink=SqlEnvelopeSink(raw),
            dead_letters=SqlDeadLetters(raw),
        )
    with connect_app(values) as kl_conn:
        kl_conn.execute("SET ROLE ct_kl_ingest")
        kl_conn.commit()
        index = link.load_index(kl_conn)
        report = ingest_once(
            result,
            root=args.root,
            kl_conn=kl_conn,
            embedder=embed.FastEmbedder(_model_dir(values)),
            cache=embed.PgEmbeddingCache(kl_conn),
            index=index,
        )
        kl_conn.commit()
    final = replace(
        report,
        seconds=round(time.perf_counter() - started, 3),
        extra={"s3_uploaded": uploaded, "s3_unchanged": unchanged, "load_id": load_id},
    )
    sys.stdout.write(json.dumps(asdict(final), sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
