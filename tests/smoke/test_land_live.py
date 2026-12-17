"""Live check of the land step on the real data/raw folder (Phase 3, task 3.3).

Each test runs its landing inside a transaction that the fixture rolls back, so the database keeps
no probe rows. The acceptance landing itself is `python -m ct_loader.land` (commits). Needs
`make up-core`, `make db-migrate` and the files in data/raw (the hash checks read about 1.6 GB).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from ct_loader.db import connect_loader, new_load_id
from ct_loader.land import PHASE3_FILES, land, read_manifest, verify

Conn = psycopg.Connection[tuple[object, ...]]
NOW = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)


@pytest.fixture
def loader(settings: dict[str, str]) -> Iterator[Conn]:
    conn = connect_loader(settings)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def raw_root(repo_root: Path) -> Path:
    return repo_root / "data" / "raw"


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def test_land_twice_second_is_noop(loader: Conn, raw_root: Path) -> None:
    land(loader, raw_root, load_id=new_load_id("land", NOW), now=NOW)
    before = _one(loader, "SELECT count(*) FROM raw.manifest")
    second = land(
        loader,
        raw_root,
        load_id=new_load_id("land", NOW + timedelta(seconds=1)),
        now=NOW + timedelta(seconds=1),
    )
    assert second == 0
    assert _one(loader, "SELECT count(*) FROM raw.manifest") == before


def test_licence_written(loader: Conn, raw_root: Path) -> None:
    land(loader, raw_root, load_id=new_load_id("land", NOW), now=NOW)
    entries = read_manifest(raw_root / "manifest.jsonl")
    for rel in PHASE3_FILES:
        entry = entries[rel]
        licence = _one(
            loader,
            "SELECT licence FROM raw.manifest WHERE source_uri = %s AND content_hash = %s",
            (f"data/raw/{rel}", entry.sha256),
        )
        assert licence == entry.licence, rel
    sources = [f"data/raw/{rel}" for rel in PHASE3_FILES]
    assert (
        _one(
            loader,
            "SELECT count(*) FROM raw.manifest WHERE source_uri = ANY(%s) AND licence = 'unknown'",
            (sources,),
        )
        == 0
    )


def test_verify_matches_after_land(loader: Conn, raw_root: Path) -> None:
    land(loader, raw_root, load_id=new_load_id("land", NOW), now=NOW)
    entries = read_manifest(raw_root / "manifest.jsonl")
    for rel in PHASE3_FILES:
        assert verify(loader, raw_root, rel) == entries[rel].sha256, rel
