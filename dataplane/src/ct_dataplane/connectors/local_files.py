"""Local-files connector: any file under a directory (Phase 1, task 1.5; docs/CONNECTORS.md).

UTF-8 text is carried inline as payload {"text": ...}. Other files are not read into the record:
they are kept as blob_ref "local://<relative path>" with their SHA-256, so the bytes stay where
they are. A .json file that does not parse is dead-lettered. The ACL is configured per connector,
as for the tabular connector, and is never empty.
"""

from __future__ import annotations

import json
import mimetypes
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import (
    Mark,
    listing,
    mark_parse,
    mark_text,
    read_regular_file,
)
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "local_files"


def _mime(rel: str) -> str:
    guessed, _ = mimetypes.guess_type(rel)
    return guessed or "application/octet-stream"


class LocalFilesConnector:
    name = SOURCE

    def __init__(
        self,
        root: Path,
        *,
        acl_principals: tuple[str, ...],
        load_id: str,
        ingested_at: datetime,
    ) -> None:
        if not acl_principals:
            raise ValueError(
                "acl_principals must not be empty: "
                "a missing ACL is a dead letter, not an empty list"
            )
        self._root = root
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [mark[1] for mark, _, _ in listing(self._root, "*")]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after = mark_parse(cursor)
        for mark, path, problem in listing(self._root, "*"):
            if after is not None and mark <= after:
                continue
            yield self._read_one(mark, path, problem)

    def _read_one(self, mark: Mark, path: Path, problem: str | None) -> Item:
        cursor = mark_text(mark)
        rel = mark[1]
        if problem is not None:
            return RecordError(source_uri=rel, error=problem, cursor=cursor)
        try:
            data = read_regular_file(path)
        except OSError as exc:
            return RecordError(
                source_uri=rel, error=f"could not read file: {type(exc).__name__}", cursor=cursor
            )
        try:
            text: str | None = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is not None and rel.endswith(".json"):
            try:
                json.loads(text)
            except ValueError as exc:
                return RecordError(source_uri=rel, error=f"invalid JSON: {exc}", cursor=cursor)
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=rel,
            content_hash=sha256_hex(data),
            mime_type=_mime(rel),
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=str(mark[0]),
            modified_at=datetime.fromtimestamp(mark[0] / 1_000_000_000, tz=UTC),
            acl_principals=self._acl,
            payload={"text": text} if text is not None else None,
            blob_ref=None if text is not None else f"local://{rel}",
        )
        return ReadResult(envelope=envelope, cursor=cursor)
