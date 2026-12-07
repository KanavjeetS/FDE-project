"""Shared file listing and cursor marks for the file-based connectors (Phase 1, task 1.5).

A cursor is "<mtime_ns>|<relative path>". Files are listed in cursor order (mtime, then path), so
an incremental read resumes after the last file handled and picks up any file changed since.

Links are never followed. A symbolic link to a file, and a symbolic link to a folder, is listed
with a problem text and is never opened or walked. The connector turns that into a dead letter, so
the refusal is recorded rather than silently skipped. Plain directories are not listed: their
files are.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

Mark = tuple[int, str]
Entry = tuple[Mark, Path, str | None]

LINK_PROBLEM = "symbolic link refused: links are not followed"


def mark_text(mark: Mark) -> str:
    return f"{mark[0]}|{mark[1]}"


def mark_parse(cursor: str | None) -> Mark | None:
    if cursor is None:
        return None
    mtime, _, rel = cursor.partition("|")
    return (int(mtime), rel)


def listing(root: Path, pattern: str) -> list[Entry]:
    """Files under root whose name matches pattern, in cursor order, with a problem text if refused.

    Linked folders are listed whatever the pattern, so a folder the connector will not walk is
    visible in the dead letters.
    """
    found: list[Entry] = []
    for path in root.rglob("*"):
        if path.is_symlink() and path.is_dir():
            problem: str | None = LINK_PROBLEM
        elif path.is_dir() or not fnmatch.fnmatch(path.name, pattern):
            continue
        elif path.is_symlink():
            problem = LINK_PROBLEM
        elif path.is_file():
            problem = None
        else:
            continue
        rel = path.relative_to(root).as_posix()
        found.append(((path.lstat().st_mtime_ns, rel), path, problem))
    return sorted(found, key=lambda entry: entry[0])
