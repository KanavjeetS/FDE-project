"""G8.1: every source type lands through its Phase 1 connector; a rerun embeds 0 chunks; the data
version does not move on a rerun; changing one document re-embeds only its chunks.

The live rerun runs the same entry point as `make kl-ingest` (python -m
ct_knowledge.ingest.pipeline).
The one-document change is not run against the shared corpus; its logic is checked offline in
knowledge/tests/test_kl_pipeline.py and the skip reason says so.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import pytest

from gate8.support import REPO_ROOT, one, rows

SOURCE_TYPES = {"documents", "local_files", "postgres_cdc", "s3", "sharepoint", "tabular"}


def test_every_source_type_landed_through_its_connector(owner_conn: Any) -> None:
    landed = {
        str(system)
        for (system,) in rows(owner_conn, "SELECT DISTINCT source_system FROM kl.doc_location")
    }

    missing = SOURCE_TYPES - landed
    assert not missing, f"source types with no location in kl.doc_location: {sorted(missing)}"


def test_every_source_type_has_its_permissions_in_the_raw_layer(owner_conn: Any) -> None:
    systems = {
        str(system)
        for (system,) in rows(owner_conn, "SELECT DISTINCT source_system FROM raw.location_acl")
    }

    missing = SOURCE_TYPES - systems
    assert not missing, f"source types with no ACL rows in raw.location_acl: {sorted(missing)}"


def _ingest_report(values: dict[str, str]) -> dict[str, Any]:
    """One real ingest pass with the Makefile's entry point. The report is the last JSON line."""
    env = {**os.environ, **values}
    completed = subprocess.run(
        [sys.executable, "-m", "ct_knowledge.ingest.pipeline"],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    assert completed.returncode == 0, "the ingest pass failed (see its own log, not printed here)"
    lines = [line for line in completed.stdout.splitlines() if line.strip().startswith("{")]
    assert lines, "the ingest pass printed no JSON report"
    return dict(json.loads(lines[-1]))


def test_a_rerun_of_the_unchanged_corpus_embeds_zero_chunks(kl_values: dict[str, str]) -> None:
    report = _ingest_report(kl_values)

    assert report["embed_calls"] == 0, "a rerun must not call the embedder"
    assert report["chunks_new"] == 0, "a rerun must not write new chunks"
    assert report["documents_new"] == 0
    assert report["changed"] is False


def test_a_rerun_of_the_unchanged_corpus_keeps_the_data_version(kl_values: dict[str, str]) -> None:
    report = _ingest_report(kl_values)

    assert report["data_version_before"] == report["data_version_after"]


def test_every_indexed_location_carries_exactly_the_acl_the_sidecar_gives_it(
    owner_conn: Any,
) -> None:
    """Regression for the Gate 8 bench leak (1 of 91 in B3, B4, B8): no stale ACL in kl.

    After make kl-corpus regenerated the corpus, 1345 bucket objects of the old corpus had no row
    in acl.jsonl. They were dead-lettered, but kl kept their locations and chunks under the old ACL,
    so a user that ACL named (ct-ap-clerk, group:finance) got back a document no ACL source grants
    any more. Every location kl holds must be named by the sidecar, with the same principals.
    """
    sidecar = REPO_ROOT / "data" / "raw" / "enterprise" / "acl.jsonl"
    if not sidecar.is_file():
        pytest.skip("data/raw/enterprise/acl.jsonl is absent: run make kl-corpus")
    acl: dict[tuple[str, str], frozenset[str]] = {}
    for line in sidecar.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            acl[(str(row["source_system"]), str(row["source_uri"]))] = frozenset(row["principals"])
    indexed = rows(owner_conn, "SELECT source_system, source_uri, principals FROM kl.doc_location")
    unnamed = [(s, u) for s, u, _ in indexed if (str(s), str(u)) not in acl]
    differ = [
        (s, u)
        for s, u, p in indexed
        if (str(s), str(u)) in acl and frozenset(p) != acl[(str(s), str(u))]
    ]
    assert not unnamed, f"{len(unnamed)} kl locations have no ACL in the sidecar: {unnamed[:3]}"
    assert not differ, f"{len(differ)} kl locations carry an ACL the sidecar does not: {differ[:3]}"


def test_every_chunk_acl_is_the_union_of_its_locations(owner_conn: Any) -> None:
    """The chunk principals RLS filters on equal the union of the document's live locations."""
    mismatched = one(
        owner_conn,
        "SELECT count(*) FROM ("
        " SELECT c.content_hash FROM kl.chunk AS c"
        " LEFT JOIN LATERAL ("
        "  SELECT array_agg(DISTINCT p ORDER BY p) AS acl FROM kl.doc_location AS l,"
        "  unnest(l.principals) AS p WHERE l.content_hash = c.content_hash) AS u ON true"
        " WHERE u.acl IS NULL OR NOT (c.principals @> u.acl AND u.acl @> c.principals)"
        ") AS bad",
    )
    assert int(mismatched) == 0, f"{mismatched} chunks carry an ACL their locations do not"


def test_the_data_version_is_a_bumped_counter_on_the_dev_database(owner_conn: Any) -> None:
    version = one(owner_conn, "SELECT version FROM kl.data_version WHERE id = 1")

    assert version is not None and int(version) >= 1, "the first load must bump kl.data_version"


@pytest.mark.skip(
    reason="needs a changed copy of the shared corpus; the same logic is checked offline by "
    "knowledge/tests/test_kl_pipeline.py (test_plan_replaces_a_document_whose_content_changed and "
    "test_prepare_embeds_only_new_chunks_and_a_second_run_embeds_nothing)"
)
def test_changing_one_document_reembeds_only_its_chunks() -> None:  # pragma: no cover
    raise AssertionError("not run live")
