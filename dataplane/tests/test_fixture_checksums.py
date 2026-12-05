"""Fixture checksums (Phase 1, task 1.4): a changed or unlisted fixture fails the suite.

Every file under tests/fixtures is listed, with its SHA-256, in tests/fixtures/SHA256SUMS. A
fixture that changes must be re-recorded on purpose; it is never edited silently.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
MANIFEST = FIXTURES / "SHA256SUMS"

SOURCE_TYPES = {
    "tabular",
    "local_files",
    "s3",
    "documents",
    "xes_ocel",
    "gleif",
    "postgres_cdc",
    "mysql_mariadb",
    "erpnext",
    "rest_api",
    "sharepoint",
}


def _recorded() -> dict[str, str]:
    recorded: dict[str, str] = {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        digest, name = line.split("  ", 1)
        recorded[name] = digest
    return recorded


def _on_disk() -> set[str]:
    return {
        path.relative_to(FIXTURES).as_posix()
        for path in FIXTURES.rglob("*")
        if path.is_file() and path.name != "SHA256SUMS"
    }


def test_every_recorded_fixture_matches_its_checksum() -> None:
    recorded = _recorded()
    assert recorded, "the manifest lists no fixtures"
    for name, digest in recorded.items():
        actual = hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
        assert actual == digest, f"{name} changed; re-record SHA256SUMS on purpose"


def test_every_fixture_on_disk_is_listed() -> None:
    assert _on_disk() == set(_recorded()), "fixtures and SHA256SUMS disagree"


def test_every_source_type_has_a_fixture_directory() -> None:
    directories = {path.name for path in FIXTURES.iterdir() if path.is_dir()}
    assert directories >= SOURCE_TYPES
