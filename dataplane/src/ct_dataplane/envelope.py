"""The one record format every connector emits (Phase 1, task 1.1; DESIGN section 11).

An Envelope describes one version of one source object: where it came from, its content hash,
who may see it, and either its payload or a reference to a stored blob. Construction validates
every field, so a connector cannot create a record the rest of the pipeline would have to trust.
Exact de-duplication (one content object, many locations) keys on `content_hash`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

_SOURCE_SYSTEM = re.compile(r"^[a-z][a-z0-9_]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MIME = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$")


def sha256_hex(data: bytes) -> str:
    """Lower-case hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def normalise_text(text: str) -> str:
    """The form text is hashed in: LF line endings and no trailing spaces on any line.

    Only presentation differences are removed. Digits, dates and words are never touched,
    so "net 30 days" and "net 60 days" keep different hashes.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines)


def hash_text(text: str) -> str:
    """SHA-256 of the normalised text, encoded as UTF-8."""
    return sha256_hex(normalise_text(text).encode("utf-8"))


def _require_text(field: str, value: str) -> None:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} must be a non-empty string without surrounding spaces")


def _require_aware(field: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware (use UTC)")


@dataclass(frozen=True)
class Envelope:
    """One version of one source object, as emitted by a connector."""

    source_system: str
    source_uri: str
    content_hash: str
    mime_type: str
    ingested_at: datetime
    load_id: str
    source_version: str | None = None
    modified_at: datetime | None = None
    acl_principals: tuple[str, ...] = ()
    payload: Mapping[str, object] | None = None
    blob_ref: str | None = None

    def __post_init__(self) -> None:
        if not _SOURCE_SYSTEM.match(self.source_system):
            raise ValueError(
                f"source_system must match {_SOURCE_SYSTEM.pattern}: {self.source_system!r}"
            )
        _require_text("source_uri", self.source_uri)
        if not _SHA256.match(self.content_hash):
            raise ValueError("content_hash must be 64 lower-case hex characters")
        if not _MIME.match(self.mime_type):
            raise ValueError("mime_type must be type/subtype with no parameters")
        _require_text("load_id", self.load_id)
        _require_aware("ingested_at", self.ingested_at)
        if self.modified_at is not None:
            _require_aware("modified_at", self.modified_at)
        if self.source_version is not None:
            _require_text("source_version", self.source_version)

        for principal in self.acl_principals:
            if not isinstance(principal, str) or not principal or principal != principal.strip():
                raise ValueError("acl_principals entries must be non-empty strings")
            if "," in principal:
                # ct.principals is a comma-separated list (migration 0003), so a comma would split
                # one principal into two. The database refuses it too; this fails earlier.
                raise ValueError(f"acl_principals entries must not contain a comma: {principal!r}")
        # Sorted and unique, so the same permissions always produce the same record.
        object.__setattr__(self, "acl_principals", tuple(sorted(set(self.acl_principals))))

        if (self.payload is None) == (self.blob_ref is None):
            raise ValueError("exactly one of payload or blob_ref must be set")
        if self.blob_ref is not None:
            _require_text("blob_ref", self.blob_ref)
        if self.payload is not None:
            object.__setattr__(self, "payload", dict(self.payload))
