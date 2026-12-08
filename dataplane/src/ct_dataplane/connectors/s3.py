"""S3 connector: the objects under one bucket prefix (Phase 1, task 1.5; docs/CONNECTORS.md).

The connector reads through an ObjectStore, so the tests use a fake store and the live run uses
Boto3Store, a thin adapter over a boto3 S3 client (SeaweedFS locally, AWS in staging). Each object
version is one envelope with the SHA-256 of its bytes as content_hash. UTF-8 text is carried inline;
other objects stay in the bucket and are referenced as blob_ref "s3://<bucket>/<key>".

The ACL is configured per connector, as for the file connectors and never empty. Object ACLs are
not read here, so a connector run is only as accurate as the principals configured for it.
A read that fails is dead-lettered with the key; the run continues with the next object.
"""

from __future__ import annotations

import mimetypes
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError  # type: ignore[import-untyped]

from ct_dataplane.connector import Item, ReadResult, RecordError
from ct_dataplane.connectors.filemarks import MAX_FILE_BYTES, Mark, mark_parse, mark_text
from ct_dataplane.envelope import Envelope, sha256_hex

SOURCE = "s3"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NANOSECONDS = 1_000_000_000


class StoreError(Exception):
    """An object could not be listed or read. The message names the failure, never a secret."""


@dataclass(frozen=True)
class StoredObject:
    key: str
    etag: str
    last_modified_ns: int


class ObjectStore(Protocol):
    def listing(self) -> list[StoredObject]: ...

    def read(self, key: str) -> bytes: ...

    def location(self, key: str) -> str: ...


def _mime(key: str) -> str:
    guessed, _ = mimetypes.guess_type(key)
    return guessed or "application/octet-stream"


def _to_ns(moment: datetime) -> int:
    """Nanoseconds since the epoch, computed in integers so no precision is lost."""
    delta = moment - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * _NANOSECONDS + delta.microseconds * 1_000


class S3Connector:
    name = SOURCE

    def __init__(
        self,
        store: ObjectStore,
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
        self._store = store
        self._acl = acl_principals
        self._load_id = load_id
        self._ingested_at = ingested_at

    def discover(self) -> Iterable[str]:
        return [obj.key for obj in self._listing()]

    def read_incremental(self, cursor: str | None) -> Iterator[Item]:
        after: Mark | None = mark_parse(cursor)
        for obj in self._listing():
            if after is not None and (obj.last_modified_ns, obj.key) <= after:
                continue
            yield self._read_one(obj)

    def _listing(self) -> list[StoredObject]:
        return sorted(self._store.listing(), key=lambda obj: (obj.last_modified_ns, obj.key))

    def _read_one(self, obj: StoredObject) -> Item:
        cursor = mark_text((obj.last_modified_ns, obj.key))
        try:
            data = self._store.read(obj.key)
        except StoreError as exc:
            return RecordError(
                source_uri=obj.key,
                error=f"could not read object: {exc}",
                cursor=cursor,
            )
        try:
            text: str | None = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        envelope = Envelope(
            source_system=SOURCE,
            source_uri=obj.key,
            content_hash=sha256_hex(data),
            mime_type=_mime(obj.key),
            ingested_at=self._ingested_at,
            load_id=self._load_id,
            source_version=obj.etag,
            modified_at=_EPOCH + timedelta(microseconds=obj.last_modified_ns // 1_000),
            acl_principals=self._acl,
            payload={"text": text} if text is not None else None,
            blob_ref=None if text is not None else self._store.location(obj.key),
        )
        return ReadResult(envelope=envelope, cursor=cursor)


class Boto3Store:
    """An ObjectStore over one bucket and key prefix of a boto3 S3 client."""

    def __init__(self, client: Any, *, bucket: str, prefix: str = "") -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = prefix

    def listing(self) -> list[StoredObject]:
        found: list[StoredObject] = []
        token: str | None = None
        while True:
            request: dict[str, Any] = {"Bucket": self._bucket, "Prefix": self._prefix}
            if token is not None:
                request["ContinuationToken"] = token
            try:
                page = self._client.list_objects_v2(**request)
            except (BotoCoreError, ClientError) as exc:
                raise StoreError(f"listing failed: {type(exc).__name__}") from exc
            for item in page.get("Contents", []):
                found.append(
                    StoredObject(
                        key=str(item["Key"]),
                        etag=str(item["ETag"]).strip('"'),
                        last_modified_ns=_to_ns(item["LastModified"]),
                    )
                )
            if not page.get("IsTruncated"):
                return found
            token = str(page["NextContinuationToken"])

    def read(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            # Read one byte past the cap, so an object too large is refused without being held.
            body: bytes = response["Body"].read(MAX_FILE_BYTES + 1)
        except (BotoCoreError, ClientError) as exc:
            raise StoreError(f"read failed: {type(exc).__name__}") from exc
        if len(body) > MAX_FILE_BYTES:
            raise StoreError(f"object is larger than {MAX_FILE_BYTES} bytes")
        return body

    def put(self, key: str, data: bytes) -> None:
        try:
            self._client.put_object(Bucket=self._bucket, Key=key, Body=data)
        except (BotoCoreError, ClientError) as exc:
            raise StoreError(f"write failed: {type(exc).__name__}") from exc

    def location(self, key: str) -> str:
        return f"s3://{self._bucket}/{key}"
