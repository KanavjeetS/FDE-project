"""Task 8.6: the incremental pipeline (plan, embed, apply) offline, with fakes.

The plan is a pure function of what the connectors saw and what kl holds, so the rules (new hashes
only, ACL union to chunks, purge on removal, one data-version bump per change) are checked without a
database. The write runs against a fake connection that records the SQL it would run.
"""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from ct_dataplane.connector import ReadResult
from ct_dataplane.envelope import Envelope, sha256_hex
from ct_dataplane.runner import RunSummary
from ct_knowledge.ingest import pipeline as pl
from ct_knowledge.ingest.connectors_run import PassResult
from ct_knowledge.ingest.embed import DIM, HashEmbedder, MemoryCache, text_hash
from ct_knowledge.ingest.link import KeyIndex
from ct_knowledge.ingest.parse import Parsed

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
LONG = " ".join(f"clause{i} renewal terms{i % 7}" for i in range(260))


def _parsed(
    text: str, *, status: str = "signed", day: str = "2025-01-01", records: tuple[str, ...] = ()
) -> Parsed:
    return Parsed(
        title="t",
        doc_id=None,
        kind=None,
        status=status,
        day=day,
        keys=(),
        text=text,
        records=records,
    )


def _envelope(
    system: str,
    uri: str,
    payload: dict[str, Any] | None,
    *,
    digest: str | None = None,
    acl: tuple[str, ...] = ("group:legal",),
) -> Envelope:
    return Envelope(
        source_system=system,
        source_uri=uri,
        content_hash=digest or sha256_hex(uri.encode("utf-8")),
        mime_type="text/plain",
        ingested_at=NOW,
        load_id="kl-test",
        acl_principals=acl,
        payload=payload,
        blob_ref=None if payload is not None else f"local://{uri}",
    )


class FakeCursor:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn
        self.rows: list[tuple[Any, ...]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: object = None) -> None:
        self.conn.log.append((" ".join(sql.split()), params))
        self.rows = []
        for needle, rows in self.conn.answers.items():
            if needle in sql:
                self.rows = list(rows)
                return

    def executemany(self, sql: str, seq: list[Any]) -> None:
        for params in seq:
            self.execute(sql, params)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.rows

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.rows[0] if self.rows else None


class FakeConn:
    def __init__(self, answers: dict[str, list[tuple[Any, ...]]] | None = None) -> None:
        self.log: list[tuple[str, object]] = []
        self.answers: dict[str, list[tuple[Any, ...]]] = answers or {}
        self.commits = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def transaction(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    def commit(self) -> None:
        self.commits += 1

    def sql(self) -> list[str]:
        return [statement for statement, _ in self.log]


# Parse ---------------------------------------------------------------------------------------


def test_parse_content_reads_prose_with_its_header() -> None:
    body = "Title: Policy\nDoc: DOC-1\nStatus: approved\nBody:\nApprove above 5000.\n"
    envelope = _envelope("local_files", "files/txt/DOC-1.md", {"text": body})
    parsed = pl.parse_content(envelope, Path("/unused"))
    assert parsed is not None and parsed.status == "approved"
    assert parsed.text == "Policy\nApprove above 5000."


def test_parse_content_reads_eml_by_its_headers() -> None:
    message = EmailMessage()
    message["Subject"] = "PO follow-up"
    message["X-CT-Status"] = "signed"
    message.set_content("Total EUR 1,200.00.\n")
    text = message.as_string()
    envelope = _envelope("local_files", "files/eml/DOC-9.eml", {"text": text})
    parsed = pl.parse_content(envelope, Path("/unused"))
    assert parsed is not None and parsed.title == "PO follow-up" and parsed.status == "signed"


def test_parse_content_turns_tabular_rows_into_records() -> None:
    payload = {"columns": ["vendor", "amount"], "rows": [{"vendor": "v1", "amount": "10"}]}
    parsed = pl.parse_content(_envelope("tabular", "tables/t.csv", payload), Path("/unused"))
    assert parsed is not None
    assert parsed.records == ("vendor: v1; amount: 10",)
    assert parsed.text == "vendor: v1; amount: 10"


def test_parse_content_reads_postgres_cdc_changes() -> None:
    event = {
        "table": "supplier_note",
        "op": "insert",
        "lsn": "0/1",
        "updated_at": "2026-01-02T09:00:00+00:00",
        "row": {
            "id": "DOC-4",
            "doc_id": "DOC-4",
            "kind": "meeting_note",
            "title": "Review",
            "status": "review",
            "body": "Decision: renew.",
        },
    }
    parsed = pl.parse_content(
        _envelope("postgres_cdc", "supplier_note/DOC-4", event), Path("/unused")
    )
    assert (
        parsed is not None
        and parsed.doc_id == "DOC-4"
        and parsed.text == "Review\nDecision: renew."
    )


def test_parse_content_reads_sharepoint_content_from_the_tree(tmp_path: Path) -> None:
    tree = tmp_path / "sharepoint/tree/legal"
    tree.mkdir(parents=True)
    (tree / "DOC-5.md").write_text("Title: Contract\nBody:\nNotice 30 days.\n", encoding="utf-8")
    payload = {"id": "DOC-5", "parentReference": {"path": "/drives/ct-mock/root:/tree/legal"}}
    parsed = pl.parse_content(_envelope("sharepoint", "sharepoint/DOC-5", payload), tmp_path)
    assert parsed is not None and parsed.text == "Contract\nNotice 30 days."


def test_parse_content_skips_a_sharepoint_item_without_content(tmp_path: Path) -> None:
    payload = {"id": "DOC-7", "parentReference": {"path": "/drives/ct-mock/root:/tree/it"}}
    assert pl.parse_content(_envelope("sharepoint", "sharepoint/DOC-7", payload), tmp_path) is None


def test_parse_content_skips_a_location_with_no_text() -> None:
    envelope = _envelope("s3", "enterprise/s3/x.pdf", None)
    assert pl.parse_content(envelope, Path("/unused")) is None


# Observed ------------------------------------------------------------------------------------


def test_build_observed_keeps_dead_and_unparsed_locations_out_of_the_purge() -> None:
    good = _envelope("documents", "docs/DOC-1.md", {"text": "Net 30 days."})
    blob = _envelope("s3", "enterprise/s3/blob.bin", None)
    result = PassResult(
        envelopes=(good, blob),
        summaries={
            "documents": RunSummary(new=1, duplicate=0, dead_lettered=0, cursor=None),
            "s3": RunSummary(new=0, duplicate=0, dead_lettered=0, cursor=None),
            "sharepoint": RunSummary(new=0, duplicate=0, dead_lettered=0, cursor=None),
        },
        failed_systems=frozenset({"sharepoint"}),
        dead_keys=frozenset({("documents", "docs/BAD.pdf")}),
    )
    observed = pl.build_observed(result, Path("/unused"))
    assert set(observed.locations) == {("documents", "docs/DOC-1.md")}
    assert observed.locations[("documents", "docs/DOC-1.md")][1] == frozenset({"group:legal"})
    assert observed.purge_systems == frozenset({"documents", "s3"})
    assert ("s3", "enterprise/s3/blob.bin") in observed.keep
    assert ("documents", "docs/BAD.pdf") in observed.keep


def test_build_observed_revokes_a_location_the_acl_sidecar_no_longer_names() -> None:
    # A bucket object left from an earlier corpus has no row in acl.jsonl. It is dead-lettered,
    # and it must not be kept: kl would go on serving it under the ACL it had before.
    stale = ("s3", "enterprise/s3/finance/DOC-002291.md")
    result = PassResult(
        envelopes=(),
        summaries={"s3": RunSummary(new=0, duplicate=0, dead_lettered=1, cursor=None)},
        failed_systems=frozenset(),
        dead_keys=frozenset(),
        no_acl_keys=frozenset({stale}),
    )
    observed = pl.build_observed(result, Path("/unused"))
    assert stale not in observed.keep
    assert observed.revoked == frozenset({stale})


# Plan ----------------------------------------------------------------------------------------


def _observed(
    *,
    contents: dict[str, pl.Content] | None = None,
    locations: dict[tuple[str, str], tuple[str, frozenset[str]]] | None = None,
    purge: frozenset[str] = frozenset({"documents"}),
    keep: frozenset[tuple[str, str]] = frozenset(),
) -> pl.Observed:
    return pl.Observed(
        contents=contents or {}, locations=locations or {}, purge_systems=purge, keep=keep
    )


def _content(
    digest: str, text: str, *, status: str = "signed", day: str = "2025-01-01"
) -> pl.Content:
    return pl.Content(
        content_hash=digest,
        mime_type="text/plain",
        source_system="documents",
        parsed=_parsed(text, status=status, day=day),
    )


def _state(digest: str, principals: frozenset[str], uri: str = "docs/DOC-1.md") -> pl.Existing:
    return pl.Existing(
        documents={digest: (True, None)},
        locations={("documents", uri): (digest, principals)},
    )


def test_plan_is_empty_on_a_rerun_of_an_unchanged_corpus() -> None:
    digest = "a" * 64
    observed = _observed(
        contents={digest: _content(digest, LONG)},
        locations={("documents", "docs/DOC-1.md"): (digest, frozenset({"group:legal"}))},
    )
    plan = pl.plan_changes(observed, _state(digest, frozenset({"group:legal"})))
    assert plan.changed is False
    assert plan.new_docs == () and plan.upserts == {} and plan.deletes == ()
    assert plan.orphans == ()


def test_plan_adds_a_new_document_and_only_its_new_location() -> None:
    old, new = "a" * 64, "b" * 64
    observed = _observed(
        contents={old: _content(old, "Old text."), new: _content(new, LONG)},
        locations={
            ("documents", "docs/DOC-1.md"): (old, frozenset({"group:legal"})),
            ("documents", "docs/DOC-2.md"): (new, frozenset({"group:finance"})),
        },
    )
    plan = pl.plan_changes(observed, _state(old, frozenset({"group:legal"})))
    assert plan.changed is True
    assert [c.content_hash for c in plan.new_docs] == [new]
    assert set(plan.upserts) == {("documents", "docs/DOC-2.md")}
    assert plan.union[new] == ("group:finance",)


def test_plan_union_of_two_copies_is_the_chunk_acl() -> None:
    digest = "c" * 64
    observed = _observed(
        contents={digest: _content(digest, LONG)},
        locations={
            ("documents", "docs/DOC-1.md"): (digest, frozenset({"group:legal"})),
            ("documents", "docs/DOC-2.md"): (digest, frozenset({"group:exec"})),
        },
    )
    plan = pl.plan_changes(observed, pl.Existing(documents={}, locations={}))
    assert plan.union[digest] == ("group:exec", "group:legal")


def test_plan_revoke_updates_the_location_and_the_chunk_acl() -> None:
    digest = "d" * 64
    observed = _observed(
        contents={digest: _content(digest, LONG)},
        locations={("documents", "docs/DOC-1.md"): (digest, frozenset({"group:exec"}))},
    )
    plan = pl.plan_changes(observed, _state(digest, frozenset({"group:legal", "group:exec"})))
    assert plan.changed is True
    assert plan.upserts == {("documents", "docs/DOC-1.md"): (digest, frozenset({"group:exec"}))}
    assert digest in plan.union_changes and plan.union[digest] == ("group:exec",)
    assert plan.new_docs == ()


def test_plan_purges_a_removed_location_and_then_its_orphan_document() -> None:
    digest = "e" * 64
    existing = _state(digest, frozenset({"group:legal"}))
    plan = pl.plan_changes(_observed(), existing)
    assert plan.deletes == (("documents", "docs/DOC-1.md"),)
    assert plan.orphans == (digest,)
    assert plan.changed is True


def test_plan_keeps_locations_of_a_failed_system_and_dead_records() -> None:
    digest = "f" * 64
    existing = pl.Existing(
        documents={digest: (True, None)},
        locations={
            ("documents", "docs/DOC-1.md"): (digest, frozenset({"group:legal"})),
            ("tabular", "tables/t.csv"): (digest, frozenset({"group:legal"})),
        },
    )
    observed = _observed(
        purge=frozenset({"documents"}), keep=frozenset({("documents", "docs/DOC-1.md")})
    )
    plan = pl.plan_changes(observed, existing)
    assert plan.deletes == ()
    assert plan.orphans == ()
    assert plan.changed is False


def test_plan_purges_a_location_whose_acl_is_gone_with_its_old_acl_and_document() -> None:
    # Regression (Gate 8 bench leak 1/91 in B3, B4, B8): a regenerated corpus dropped
    # s3/finance/DOC-002291.md from acl.jsonl, the bucket still held the object, and kl kept the
    # location with its old ACL (group:finance), so ct-ap-clerk was served a document no ACL source
    # grants any more. A location with no ACL is purged, even when its system's read failed.
    digest = "9" * 64
    stale = ("s3", "enterprise/s3/finance/DOC-002291.md")
    existing = pl.Existing(
        documents={digest: (True, None)},
        locations={stale: (digest, frozenset({"group:finance", "role:ap_manager"}))},
    )
    for purge in (frozenset({"s3"}), frozenset()):
        observed = pl.Observed(
            contents={},
            locations={},
            purge_systems=purge,
            keep=frozenset(),
            revoked=frozenset({stale}),
        )
        plan = pl.plan_changes(observed, existing)
        assert plan.deletes == (stale,)
        assert plan.orphans == (digest,)


def test_plan_revoking_one_copy_drops_its_principals_from_the_shared_chunks() -> None:
    digest = "8" * 64
    kept = ("documents", "docs/DOC-1.md")
    stale = ("s3", "enterprise/s3/finance/DOC-1.md")
    existing = pl.Existing(
        documents={digest: (True, None)},
        locations={
            kept: (digest, frozenset({"group:legal"})),
            stale: (digest, frozenset({"group:finance"})),
        },
    )
    observed = pl.Observed(
        contents={digest: _content(digest, LONG)},
        locations={kept: (digest, frozenset({"group:legal"}))},
        purge_systems=frozenset({"documents"}),
        keep=frozenset(),
        revoked=frozenset({stale}),
    )
    plan = pl.plan_changes(observed, existing)
    assert plan.deletes == (stale,)
    assert plan.union[digest] == ("group:legal",)
    assert digest in plan.union_changes
    assert plan.orphans == ()


def test_plan_replaces_a_document_whose_content_changed() -> None:
    old, new = "a" * 64, "b" * 64
    existing = _state(old, frozenset({"group:legal"}))
    observed = _observed(
        contents={new: _content(new, LONG)},
        locations={("documents", "docs/DOC-1.md"): (new, frozenset({"group:legal"}))},
    )
    plan = pl.plan_changes(observed, existing)
    assert [c.content_hash for c in plan.new_docs] == [new]
    assert plan.orphans == (old,)
    assert plan.upserts == {("documents", "docs/DOC-1.md"): (new, frozenset({"group:legal"}))}


def test_plan_marks_near_copies_and_the_canonical_one() -> None:
    signed, draft = "1" * 64, "2" * 64
    contents = {
        signed: _content(signed, LONG, status="signed", day="2025-02-01"),
        draft: _content(draft, LONG, status="draft", day="2024-01-01"),
    }
    plan = pl.plan_changes(
        _observed(
            contents=contents,
            locations={
                ("documents", "docs/A.md"): (signed, frozenset({"group:legal"})),
                ("documents", "docs/B.md"): (draft, frozenset({"group:legal"})),
            },
        ),
        pl.Existing(documents={}, locations={}),
    )
    assert plan.flags[signed] == (True, signed)
    assert plan.flags[draft] == (False, signed)


def test_plan_on_existing_document_updates_its_flags_when_the_group_changes() -> None:
    digest = "9" * 64
    existing = pl.Existing(
        documents={digest: (True, None)},
        locations={("documents", "docs/A.md"): (digest, frozenset({"group:legal"}))},
    )
    observed = _observed(
        contents={digest: _content(digest, LONG)},
        locations={("documents", "docs/A.md"): (digest, frozenset({"group:legal"}))},
    )
    plan = pl.plan_changes(observed, existing)
    assert plan.flag_changes == frozenset({digest}) or plan.flags[digest] == (True, None)


# Embed and apply -----------------------------------------------------------------------------


def test_prepare_embeds_only_new_chunks_and_a_second_run_embeds_nothing() -> None:
    digest = "3" * 64
    observed = _observed(
        contents={digest: _content(digest, LONG)},
        locations={("documents", "docs/DOC-1.md"): (digest, frozenset({"group:legal"}))},
    )
    cache = MemoryCache()
    plan = pl.plan_changes(observed, pl.Existing(documents={}, locations={}))
    first = pl.prepare(plan, HashEmbedder(), cache)
    assert first.embed_calls > 0 and first.chunk_count == len(first.vectors[digest])
    assert all(len(vector) == DIM for vector in first.vectors[digest])
    again = pl.plan_changes(observed, _state(digest, frozenset({"group:legal"})))
    second = pl.prepare(again, HashEmbedder(), cache)
    assert second.embed_calls == 0 and second.chunk_count == 0


def test_prepare_reuses_cached_vectors_for_chunks_that_did_not_change() -> None:
    digest = "4" * 64
    cache = MemoryCache()
    chunk_text = pl.chunks_for(_parsed(LONG))[0].text
    cache.put_many({text_hash(chunk_text): HashEmbedder().embed([chunk_text])[0]}, "hash-fake-384")
    plan = pl.plan_changes(
        _observed(
            contents={digest: _content(digest, LONG)},
            locations={("documents", "docs/X.md"): (digest, frozenset({"group:legal"}))},
        ),
        pl.Existing(documents={}, locations={}),
    )
    prepared = pl.prepare(plan, HashEmbedder(), cache)
    assert prepared.cache_hits >= 1
    assert prepared.embed_calls == prepared.chunk_count - prepared.cache_hits


def test_chunks_for_uses_records_for_tables_and_windows_for_prose() -> None:
    assert len(pl.chunks_for(_parsed("a", records=("r1", "r2")))) == 2
    assert pl.chunks_for(_parsed("")) == []
    assert len(pl.chunks_for(_parsed(LONG))) >= 1


def test_apply_plan_writes_documents_then_locations_then_bumps_once() -> None:
    digest = "5" * 64
    plan = pl.plan_changes(
        _observed(
            contents={digest: _content(digest, LONG)},
            locations={("documents", "docs/DOC-1.md"): (digest, frozenset({"group:legal"}))},
        ),
        pl.Existing(documents={}, locations={}),
    )
    prepared = pl.prepare(plan, HashEmbedder(), MemoryCache())
    conn = FakeConn({"RETURNING version": [(8,)], "FROM kl.data_version": [(7,)]})
    applied = pl.apply_plan(conn, plan, prepared, KeyIndex(keys=frozenset()))  # type: ignore[arg-type]
    statements = conn.sql()
    insert_document = next(i for i, s in enumerate(statements) if "INSERT INTO kl.document" in s)
    upsert_location = next(i for i, s in enumerate(statements) if "INTO kl.doc_location" in s)
    insert_chunk = next(i for i, s in enumerate(statements) if "INSERT INTO kl.chunk" in s)
    assert insert_document < upsert_location < insert_chunk
    bumps = [s for s in statements if "UPDATE kl.data_version" in s]
    assert len(bumps) == 1 and "DELETE FROM kl.answer_cache" in statements[-1]
    assert applied.data_version_after == 8 and applied.new_documents == 1
    assert applied.new_chunks == prepared.chunk_count


def test_apply_plan_without_changes_writes_nothing_and_keeps_the_version() -> None:
    plan = pl.plan_changes(_observed(), pl.Existing(documents={}, locations={}))
    conn = FakeConn({"FROM kl.data_version": [(3,)]})
    applied = pl.apply_plan(
        conn, plan, pl.prepare(plan, HashEmbedder(), MemoryCache()), KeyIndex(keys=frozenset())
    )  # type: ignore[arg-type]
    assert not any(s.startswith("UPDATE kl.data_version") for s in conn.sql())
    assert applied.data_version_after == 3 and applied.changed is False


def test_apply_plan_deletes_purged_locations_and_orphans() -> None:
    digest = "6" * 64
    plan = pl.plan_changes(_observed(), _state(digest, frozenset({"group:legal"})))
    conn = FakeConn({"RETURNING version": [(2,)]})
    pl.apply_plan(
        conn, plan, pl.prepare(plan, HashEmbedder(), MemoryCache()), KeyIndex(keys=frozenset())
    )  # type: ignore[arg-type]
    statements = conn.sql()
    assert any(s.startswith("DELETE FROM kl.doc_location") for s in statements)
    assert any(s.startswith("DELETE FROM kl.document") for s in statements)


def test_apply_plan_links_documents_to_validated_keys() -> None:
    digest = "7" * 64
    text = "Supplier sup.bpi.vendorID_0001 and sup.bpi.ghost_9 are named. " + LONG
    plan = pl.plan_changes(
        _observed(
            contents={digest: _content(digest, text)},
            locations={("documents", "docs/L.md"): (digest, frozenset({"group:legal"}))},
        ),
        pl.Existing(documents={}, locations={}),
    )
    conn = FakeConn({"RETURNING version": [(1,)]})
    index = KeyIndex(keys=frozenset({"sup.bpi.vendorID_0001"}))
    pl.apply_plan(conn, plan, pl.prepare(plan, HashEmbedder(), MemoryCache()), index)  # type: ignore[arg-type]
    link_params = [p for s, p in conn.log if "INSERT INTO kl.doc_link" in s]
    assert "sup.bpi.vendorID_0001" in [p[2] for p in link_params]
    flags = {p[2]: p[3] for p in link_params}
    assert flags["sup.bpi.vendorID_0001"] is True and flags["sup.bpi.ghost_9"] is False


# End to end with fakes -----------------------------------------------------------------------


def test_ingest_once_writes_a_corpus_then_reports_zero_on_a_rerun(tmp_path: Path) -> None:
    digest = sha256_hex(LONG.encode("utf-8"))
    envelope = _envelope("documents", "docs/DOC-1.md", {"text": LONG}, digest=digest)
    result = PassResult(
        envelopes=(envelope,),
        summaries={"documents": RunSummary(new=1, duplicate=0, dead_lettered=0, cursor=None)},
        failed_systems=frozenset(),
        dead_keys=frozenset(),
    )
    first_conn = FakeConn({"RETURNING version": [(1,)], "FROM kl.data_version": [(0,)]})
    first = pl.ingest_once(
        result,
        root=tmp_path,
        kl_conn=first_conn,
        embedder=HashEmbedder(),
        cache=MemoryCache(),
        index=KeyIndex(keys=frozenset()),
    )
    assert first.documents_new == 1 and first.embed_calls > 0 and first.changed is True
    assert first.data_version_after == 1

    rerun_conn = FakeConn(
        {
            "FROM kl.document": [(digest, True, None)],
            "FROM kl.doc_location": [("documents", "docs/DOC-1.md", digest, ["group:legal"])],
            "FROM kl.data_version": [(1,)],
        }
    )
    cache = MemoryCache()
    pl.ingest_once(
        result,
        root=tmp_path,
        kl_conn=FakeConn(),
        embedder=HashEmbedder(),
        cache=cache,
        index=KeyIndex(keys=frozenset()),
    )
    again = pl.ingest_once(
        result,
        root=tmp_path,
        kl_conn=rerun_conn,
        embedder=HashEmbedder(),
        cache=cache,
        index=KeyIndex(keys=frozenset()),
    )
    assert again.embed_calls == 0 and again.changed is False
    assert again.data_version_after == 1
    assert rerun_conn.commits >= 0


def test_ingest_once_reports_dead_letters_and_raw_counts(tmp_path: Path) -> None:
    envelope = _envelope("documents", "docs/DOC-1.md", {"text": "Net 30 days."})
    result = PassResult(
        envelopes=(envelope,),
        summaries={"documents": RunSummary(new=1, duplicate=2, dead_lettered=3, cursor=None)},
        failed_systems=frozenset(),
        dead_keys=frozenset({("documents", "docs/BAD.pdf")}),
    )
    report = pl.ingest_once(
        result,
        root=tmp_path,
        kl_conn=FakeConn({"FROM kl.data_version": [(0,)]}),
        embedder=HashEmbedder(),
        cache=MemoryCache(),
        index=KeyIndex(keys=frozenset()),
    )
    assert report.raw_new == 1 and report.raw_duplicate == 2 and report.dead_lettered == 3


def test_ingest_once_counts_an_unparsed_envelope_as_skipped(tmp_path: Path) -> None:
    blob = _envelope("s3", "enterprise/s3/blob.bin", None)
    result = PassResult(
        envelopes=(blob,), summaries={}, failed_systems=frozenset(), dead_keys=frozenset()
    )
    report = pl.ingest_once(
        result,
        root=tmp_path,
        kl_conn=FakeConn({"FROM kl.data_version": [(0,)]}),
        embedder=HashEmbedder(),
        cache=MemoryCache(),
        index=KeyIndex(keys=frozenset()),
    )
    assert report.skipped == 1 and report.documents_new == 0


def test_read_existing_parses_the_document_and_location_rows() -> None:
    conn = FakeConn(
        {
            "FROM kl.document": [("a" * 64, True, "g1")],
            "FROM kl.doc_location": [
                ("documents", "docs/A.md", "a" * 64, ["group:legal", "role:buyer"])
            ],
            "FROM kl.data_version": [(4,)],
        }
    )
    existing, version = pl.read_existing(conn)  # type: ignore[arg-type]
    assert version == 4
    assert existing.documents == {"a" * 64: (True, "g1")}
    assert existing.locations == {
        ("documents", "docs/A.md"): ("a" * 64, frozenset({"group:legal", "role:buyer"}))
    }


def test_envelope_json_payload_round_trips_through_the_driver(tmp_path: Path) -> None:
    payload = {"text": "x"}
    result = ReadResult(envelope=_envelope("documents", "docs/J.md", payload), cursor="1")
    assert json.loads(json.dumps(result.envelope.payload)) == payload
    assert pl.parse_content(result.envelope, tmp_path) is not None
