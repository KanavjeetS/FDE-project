"""Unit tests for the land step (Phase 3, task 3.3): manifest, hash checks, land call order.

A fake connection stands in for Postgres; the live login and the landing are tested in
tests/smoke/test_land_live.py.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ct_dataplane.demo import PROCESS, REFERENCE
from ct_loader import land
from ct_loader.land import (
    PHASE3_FILES,
    LandError,
    ManifestEntry,
    check_files,
    file_sha256,
    read_manifest,
    verify,
)
from ct_loader.land import (
    land as land_into,
)

NOW = datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)
LOAD_ID = "land-20261213T090507Z"
FILES = ("bpi2019/one.xes", "gleif/two.zip", "ocel_sim/three.xml")
DATASETS = {
    "bpi2019/one.xes": "bpi2019",
    "gleif/two.zip": "gleif",
    "ocel_sim/three.xml": "ocel_sim",
}


class FakeResult:
    def __init__(self, row: tuple[object, ...] | None = None, rowcount: int = 1) -> None:
        self._row = row
        self.rowcount = rowcount

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class FakeConn:
    """Answers the three statement shapes land() and verify() send; records every call."""

    def __init__(self, *, new: bool = True, landed_hash: str | None = None) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.new = new
        self.landed_hash = landed_hash

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> FakeResult:
        self.executed.append((sql, tuple(params)))
        if "raw.land_file" in sql:
            return FakeResult((self.new,))
        if "FROM raw.manifest" in sql:
            return FakeResult(None if self.landed_hash is None else (self.landed_hash,))
        return FakeResult(None)


def _write_tree(root: Path) -> dict[str, str]:
    """Three small files and a matching manifest.jsonl under root; returns sha256 per file."""
    digests: dict[str, str] = {}
    lines: list[str] = []
    for rel in FILES:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f"content of {rel}\n".encode()
        path.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        digests[rel] = digest
        lines.append(
            json.dumps(
                {
                    "dataset": DATASETS[rel],
                    "relative_path": rel,
                    "sha256": digest,
                    "licence": "CC BY 4.0",
                    "gleif_publish_date": None,
                    "source_page": "https://example.invalid/page",
                    "downloaded_at": "2026-12-02T05:12:00+00:00",
                    "verified": True,
                }
            )
        )
    (root / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return digests


def _manifest_line(**overrides: object) -> str:
    record: dict[str, object] = {
        "dataset": "gleif",
        "relative_path": "gleif/x.csv.zip",
        "sha256": "ab" * 32,
        "licence": "CC0 1.0",
        "gleif_publish_date": "2026-12-02 00:00:00",
        "source_page": "https://goldencopy.example.invalid/",
        "downloaded_at": "2026-12-02T05:25:46+00:00",
        "verified": True,
    }
    record.update(overrides)
    return json.dumps(record)


def test_phase3_files_are_the_six_landed_files() -> None:
    assert PHASE3_FILES == (
        "bpi2019/BPI_Challenge_2019.xes",
        "bpi2019_ocel/BPIC19.zip",
        "ocel_sim/02_p2p.xml",
        "gleif/20261202-0000-gleif-goldencopy-lei2-golden-copy.csv.zip",
        "gleif/20261202-0000-gleif-goldencopy-repex-golden-copy.csv.zip",
        "gleif/20261202-0000-gleif-goldencopy-rr-golden-copy.csv.zip",
    )


def test_read_manifest_fields(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(
        "\n".join(
            [
                _manifest_line(),
                _manifest_line(
                    dataset="bpi2019",
                    relative_path="bpi2019/BPI_Challenge_2019.xes",
                    gleif_publish_date=None,
                    downloaded_at="2026-12-02T05:12:00",
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    entries = read_manifest(manifest)
    assert set(entries) == {"gleif/x.csv.zip", "bpi2019/BPI_Challenge_2019.xes"}
    gleif = entries["gleif/x.csv.zip"]
    assert gleif == ManifestEntry(
        dataset="gleif",
        relative_path="gleif/x.csv.zip",
        sha256="ab" * 32,
        licence="CC0 1.0",
        source_version="2026-12-02 00:00:00",
        downloaded_at=datetime(2026, 12, 2, 5, 25, 46, tzinfo=UTC),
        verified=True,
    )
    bpi = entries["bpi2019/BPI_Challenge_2019.xes"]
    assert bpi.source_version == "https://goldencopy.example.invalid/"
    assert bpi.downloaded_at == datetime(2026, 12, 2, 5, 12, tzinfo=UTC)


def test_file_sha256_streams_in_chunks(tmp_path: Path) -> None:
    path = tmp_path / "blob.bin"
    payload = b"x" * 10_000 + b"tail"
    path.write_bytes(payload)
    assert file_sha256(path, chunk=7) == hashlib.sha256(payload).hexdigest()


def test_check_files_ok(tmp_path: Path) -> None:
    digests = _write_tree(tmp_path)
    entries = read_manifest(tmp_path / "manifest.jsonl")
    check_files(tmp_path, entries, FILES)
    assert {rel: entries[rel].sha256 for rel in FILES} == digests


def test_check_files_refuses_changed_file(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    entries = read_manifest(tmp_path / "manifest.jsonl")
    (tmp_path / "gleif" / "two.zip").write_bytes(b"content of gleif/two.zip\nX")
    with pytest.raises(LandError, match=r"gleif/two\.zip"):
        check_files(tmp_path, entries, FILES)


def test_check_files_refuses_changed_file_before_any_write(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    (tmp_path / "bpi2019" / "one.xes").write_bytes(b"one byte changed")
    conn = FakeConn()
    with pytest.raises(LandError, match=r"bpi2019/one\.xes"):
        land_into(conn, tmp_path, files=FILES, load_id=LOAD_ID, now=NOW)
    assert conn.executed == []


def test_check_files_refuses_unverified(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    manifest = tmp_path / "manifest.jsonl"
    rows = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    rows[0]["verified"] = False
    manifest.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    entries = read_manifest(manifest)
    with pytest.raises(LandError, match="not verified"):
        check_files(tmp_path, entries, FILES)


def test_check_files_refuses_a_file_missing_from_the_manifest(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    entries = read_manifest(tmp_path / "manifest.jsonl")
    with pytest.raises(LandError, match="not in manifest"):
        check_files(tmp_path, entries, ("bpi2019/none.xes",))


def test_land_calls_land_file_in_order(tmp_path: Path) -> None:
    digests = _write_tree(tmp_path)
    conn = FakeConn(new=True)
    new = land_into(conn, tmp_path, files=FILES, load_id=LOAD_ID, now=NOW)
    assert new == 3
    statements = [sql for sql, _ in conn.executed]
    assert statements[0].startswith("INSERT INTO ops.load_run ")
    assert statements[-1].startswith("UPDATE ops.load_run SET finished_at")
    calls = [params for sql, params in conn.executed if "raw.land_file" in sql]
    expected = []
    for rel in FILES:
        principals = list(REFERENCE) if DATASETS[rel] == "gleif" else list(PROCESS)
        mime = "application/zip" if rel.endswith(".zip") else "application/xml"
        expected.append(
            (
                DATASETS[rel],
                f"data/raw/{rel}",
                digests[rel],
                mime,
                "https://example.invalid/page",
                datetime(2026, 12, 2, 5, 12, tzinfo=UTC),
                NOW,
                LOAD_ID,
                f"file:data/raw/{rel}",
                "CC BY 4.0",
                principals,
            )
        )
    assert calls == expected


def test_land_counts_only_new_versions(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    assert land_into(FakeConn(new=False), tmp_path, files=FILES, load_id=LOAD_ID, now=NOW) == 0


def test_land_principals_are_the_demo_constants() -> None:
    assert PROCESS == ("group:process-mining",)
    assert REFERENCE == ("group:partner-reference",)


def test_verify_returns_the_hash_when_it_matches(tmp_path: Path) -> None:
    digests = _write_tree(tmp_path)
    conn = FakeConn(landed_hash=digests["bpi2019/one.xes"])
    assert verify(conn, tmp_path, "bpi2019/one.xes") == digests["bpi2019/one.xes"]
    sql, params = conn.executed[0]
    assert "ORDER BY manifest_id DESC LIMIT 1" in sql
    assert params == ("data/raw/bpi2019/one.xes",)


def test_verify_refuses_unlanded(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    with pytest.raises(LandError, match="not landed"):
        verify(FakeConn(landed_hash=None), tmp_path, "bpi2019/one.xes")


def test_verify_refuses_changed(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    with pytest.raises(LandError, match="changed since landing"):
        verify(FakeConn(landed_hash="0" * 64), tmp_path, "bpi2019/one.xes")


def test_verify_refuses_a_missing_file(tmp_path: Path) -> None:
    _write_tree(tmp_path)
    with pytest.raises(LandError, match="missing"):
        verify(FakeConn(landed_hash="0" * 64), tmp_path, "bpi2019/absent.xes")


def test_module_exposes_the_documented_surface() -> None:
    for name in (
        "PHASE3_FILES",
        "ManifestEntry",
        "read_manifest",
        "file_sha256",
        "LandError",
        "check_files",
        "land",
        "verify",
        "main",
    ):
        assert hasattr(land, name), name
