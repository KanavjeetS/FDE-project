"""Shared file listing and cursor marks for the file-based connectors (Phase 1, task 1.5).

A cursor is "<mtime_ns>|<relative path>". Files are listed in cursor order (mtime, then path), so
an incremental read resumes after the last file handled and picks up any file changed since.
"""

from __future__ import annotations

from pathlib import Path

Mark = tuple[int, str]


def mark_text(mark: Mark) -> str:
    return f"{mark[0]}|{mark[1]}"


def mark_parse(cursor: str | None) -> Mark | None:
    if cursor is None:
        return None
    mtime, _, rel = cursor.partition("|")
    return (int(mtime), rel)


def listing(root: Path, pattern: str) -> list[tuple[Mark, Path]]:
    """Every file under root matching pattern, in cursor order."""
    found = []
    for path in root.rglob(pattern):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            found.append(((path.stat().st_mtime_ns, rel), path))
    return sorted(found, key=lambda entry: entry[0])
