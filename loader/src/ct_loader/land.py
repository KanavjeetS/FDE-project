"""Land the Phase 3 raw files into raw.manifest and hash-check them (Phase 3, task 3.3).

Every file the loader reads is first checked against data/raw/manifest.jsonl: it must exist, be
marked verified, and hash to the manifest's SHA-256. Only then is its version written, once, through
raw.land_file (the SECURITY DEFINER function of migration 0007). Nothing is written when any file
fails a check.

`land` does not commit: the caller commits the run (the CLI does), so a failure rolls the whole
landing back, including its ops.load_run row.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import psycopg

from ct_dataplane.db import REPO_ROOT
from ct_dataplane.demo import PROCESS, REFERENCE
from ct_loader import runlog
from ct_loader.db import connect_loader, new_load_id
from ct_loader.runlog import TableCounts

Conn = psycopg.Connection[tuple[object, ...]]

MANIFEST_NAME: Final[str] = "manifest.jsonl"
SOURCE_PREFIX: Final[str] = "data/raw/"
PHASE3_FILES: Final[tuple[str, ...]] = (
    "bpi2019/BPI_Challenge_2019.xes",
    "bpi2019_ocel/BPIC19.zip",
    "ocel_sim/02_p2p.xml",
    "gleif/20261202-0000-gleif-goldencopy-lei2-golden-copy.csv.zip",
    "gleif/20261202-0000-gleif-goldencopy-repex-golden-copy.csv.zip",
    "gleif/20261202-0000-gleif-goldencopy-rr-golden-copy.csv.zip",
)
MIME_BY_SUFFIX: Final[Mapping[str, str]] = {
    ".xes": "application/xml",
    ".xml": "application/xml",
    ".zip": "application/zip",
}
LAND_SQL: Final[str] = "SELECT raw.land_file(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::text[])"


class LandError(RuntimeError):
    """A file cannot be landed or verified. Nothing has been written when this is raised."""


@dataclass(frozen=True)
class ManifestEntry:
    dataset: str
    relative_path: str
    sha256: str
    licence: str
    source_version: str
    downloaded_at: datetime
    verified: bool


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def read_manifest(path: Path) -> dict[str, ManifestEntry]:
    """The manifest keyed by relative path. A path listed twice keeps its last line."""
    entries: dict[str, ManifestEntry] = {}
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                entry = ManifestEntry(
                    dataset=str(record["dataset"]),
                    relative_path=str(record["relative_path"]),
                    sha256=str(record["sha256"]).lower(),
                    licence=str(record["licence"]),
                    source_version=str(record["gleif_publish_date"] or record["source_page"]),
                    downloaded_at=_utc(datetime.fromisoformat(str(record["downloaded_at"]))),
                    verified=record["verified"] is True,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise LandError(f"{path.name} line {number} is not a manifest record") from exc
            entries[entry.relative_path] = entry
    return entries


def file_sha256(path: Path, chunk: int = 1 << 20) -> str:
    """SHA-256 of a file, read in chunks of `chunk` bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def check_files(root: Path, entries: Mapping[str, ManifestEntry], files: Sequence[str]) -> None:
    """Every file exists, is verified in the manifest and hashes to the manifest's SHA-256."""
    for rel in files:
        entry = entries.get(rel)
        if entry is None:
            raise LandError(f"{rel}: not in {MANIFEST_NAME}")
        if not entry.verified:
            raise LandError(f"{rel}: the manifest says it is not verified")
        path = root / rel
        if not path.is_file():
            raise LandError(f"{rel}: file missing under {root}")
        if file_sha256(path) != entry.sha256:
            raise LandError(f"{rel}: sha256 differs from the manifest (changed since download)")


def _principals(entry: ManifestEntry) -> list[str]:
    return list(REFERENCE) if entry.dataset == "gleif" else list(PROCESS)


def _mime(rel: str) -> str:
    for suffix, mime in MIME_BY_SUFFIX.items():
        if rel.endswith(suffix):
            return mime
    raise LandError(f"{rel}: no mime type for this suffix")


def land(
    conn: Conn,
    root: Path,
    *,
    files: Sequence[str] = PHASE3_FILES,
    load_id: str,
    now: datetime,
) -> int:
    """Land every file in `files` (in that order) and log the run; returns the new versions.

    Runs inside the caller's transaction: the caller commits, or rolls back after an error.
    """
    entries = read_manifest(root / MANIFEST_NAME)
    check_files(root, entries, files)
    stamp = _utc(now)
    runlog.start(conn, step="land", load_id=load_id, started_at=stamp)
    new = 0
    for rel in files:
        entry = entries[rel]
        row = conn.execute(
            LAND_SQL,
            (
                entry.dataset,
                f"{SOURCE_PREFIX}{rel}",
                entry.sha256,
                _mime(rel),
                entry.source_version,
                entry.downloaded_at,
                stamp,
                load_id,
                f"file:{SOURCE_PREFIX}{rel}",
                entry.licence,
                _principals(entry),
            ),
        ).fetchone()
        if row is None:
            raise LandError(f"{rel}: raw.land_file returned no row")
        if row[0] is True:
            new += 1
    runlog.finish(
        conn,
        load_id=load_id,
        status="ok",
        counts={
            "raw.manifest": TableCounts(inserted=new, updated=0, unchanged=len(files) - new),
        },
        finished_at=stamp,
    )
    return new


def verify(conn: Conn, root: Path, relative_path: str) -> str:
    """The file's SHA-256, once it matches the latest raw.manifest row for it; else LandError."""
    row = conn.execute(
        "SELECT content_hash FROM raw.manifest WHERE source_uri = %s "
        "ORDER BY manifest_id DESC LIMIT 1",
        (f"{SOURCE_PREFIX}{relative_path}",),
    ).fetchone()
    if row is None:
        raise LandError(f"{relative_path}: not landed (no raw.manifest row)")
    path = root / relative_path
    if not path.is_file():
        raise LandError(f"{relative_path}: file missing under {root}")
    actual = file_sha256(path)
    if actual != str(row[0]):
        raise LandError(
            f"{relative_path}: changed since landing (sha256 differs from raw.manifest)"
        )
    return actual


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Land the Phase 3 raw files (task 3.3).")
    parser.add_argument("--root", type=Path, default=REPO_ROOT / "data" / "raw")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    load_id = new_load_id("land", now)
    conn = connect_loader()
    try:
        new = land(conn, args.root, load_id=load_id, now=now)
        conn.commit()
    except LandError as exc:
        conn.rollback()
        print(f"land refused: {exc}", file=sys.stderr)
        return 1
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"landed new={new} of {len(PHASE3_FILES)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
