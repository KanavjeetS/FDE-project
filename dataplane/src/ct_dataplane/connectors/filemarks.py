"""Shared file listing and cursor marks for the file-based connectors (Phase 1, task 1.5).

A cursor is "<mtime_ns>|<relative path>". Files are listed in cursor order (mtime, then path), so
an incremental read resumes after the last file handled and picks up any file changed since.

Links are never followed. A symbolic link to a file, and a symbolic link to a folder, is listed
with a problem text and is never opened or walked. The connector turns that into a dead letter, so
the refusal is recorded rather than silently skipped. Plain directories are not listed: their
files are.

A file is read with read_regular_file, not Path.read_bytes. The listing and the read happen at
different times, so a file could be swapped for a link, a pipe or a device in between. The read
refuses a link in the last path component (O_NOFOLLOW), refuses anything that is not a regular
file after opening it (a pipe is opened without blocking, then refused), and refuses a file larger
than the cap. A link in a parent folder swapped in during the window is not caught (ADR-14).
"""

from __future__ import annotations

import fnmatch
import os
import stat
from pathlib import Path

Mark = tuple[int, str]
Entry = tuple[Mark, Path, str | None]

LINK_PROBLEM = "symbolic link refused: links are not followed"
MAX_FILE_BYTES = 256 * 1024 * 1024
_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


class UnsafeFileError(OSError):
    """A file the connectors refuse to read: not a regular file, or larger than the cap."""


def read_regular_file(path: Path, max_bytes: int = MAX_FILE_BYTES) -> bytes:
    """The bytes of a regular file, refusing links, pipes, devices and files over max_bytes.

    Raises OSError (UnsafeFileError for a refusal), so callers that dead-letter an unreadable file
    handle a refused one the same way.
    """
    if not getattr(os, "O_NOFOLLOW", 0):
        # Fail closed: without O_NOFOLLOW a link swapped in after the listing would be followed.
        raise UnsafeFileError("this platform cannot refuse links on open; run in WSL or Linux")
    # Checked before opening, so a device or pipe is normally never opened at all (opening some
    # devices has side effects). The fstat check below closes the window that remains.
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise UnsafeFileError(f"{path.name} is not a regular file")
    descriptor = os.open(path, _OPEN_FLAGS)  # a link as the last component fails here (ELOOP)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise UnsafeFileError(f"{path.name} is not a regular file")
        if info.st_size > max_bytes:
            raise UnsafeFileError(f"{path.name} is larger than {max_bytes} bytes")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(descriptor)
    data = b"".join(chunks)
    if len(data) > max_bytes:  # the file grew after fstat
        raise UnsafeFileError(f"{path.name} is larger than {max_bytes} bytes")
    return data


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
