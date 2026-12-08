"""S3 connector tests (Phase 1, task 1.5). Fake store and fake boto client, no network."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from ct_dataplane.connector import ReadResult, RecordError
from ct_dataplane.connectors.filemarks import mark_text
from ct_dataplane.connectors.s3 import Boto3Store, S3Connector, StoredObject, StoreError
from ct_dataplane.envelope import sha256_hex

INGESTED = datetime(2026, 12, 8, tzinfo=UTC)
ACL = ("group:finance",)
BUCKET = "ct-raw"


class FakeStore:
    def __init__(
        self,
        entries: Sequence[tuple[str, bytes, int]],
        failing: frozenset[str] = frozenset(),
    ) -> None:
        self._data = {key: data for key, data, _ in entries}
        self._meta = [
            StoredObject(key=key, etag=f"etag-{key}", last_modified_ns=ns) for key, _, ns in entries
        ]
        self._failing = failing

    def listing(self) -> list[StoredObject]:
        return list(self._meta)

    def read(self, key: str) -> bytes:
        if key in self._failing:
            raise StoreError("read failed: ClientError")
        return self._data[key]

    def location(self, key: str) -> str:
        return f"s3://{BUCKET}/{key}"


def _connector(store: FakeStore) -> S3Connector:
    return S3Connector(store, acl_principals=ACL, load_id="load-1", ingested_at=INGESTED)


def _results(items: Sequence[object]) -> list[ReadResult]:
    assert all(isinstance(item, ReadResult) for item in items), items
    return [item for item in items if isinstance(item, ReadResult)]


def test_a_text_object_is_carried_inline_with_its_hash_and_etag() -> None:
    data = b"order_id,amount\nPO-1,10\n"
    store = FakeStore([("orders-2026-11.csv", data, 1_000)])

    (result,) = _results(list(_connector(store).read_incremental(None)))

    envelope = result.envelope
    assert envelope.source_system == "s3"
    assert envelope.source_uri == "orders-2026-11.csv"
    assert envelope.content_hash == sha256_hex(data)
    assert envelope.mime_type == "text/csv"
    assert envelope.payload == {"text": "order_id,amount\nPO-1,10\n"}
    assert envelope.blob_ref is None
    assert envelope.source_version == "etag-orders-2026-11.csv"
    assert envelope.acl_principals == ACL
    assert result.cursor == mark_text((1_000, "orders-2026-11.csv"))


def test_a_binary_object_stays_in_the_bucket_and_is_referenced() -> None:
    data = b"\x89PNG\r\n\x1a\n\xff\xfe"
    store = FakeStore([("scans/page.png", data, 5)])

    (result,) = _results(list(_connector(store).read_incremental(None)))

    assert result.envelope.payload is None
    assert result.envelope.blob_ref == f"s3://{BUCKET}/scans/page.png"
    assert result.envelope.mime_type == "image/png"
    assert result.envelope.content_hash == sha256_hex(data)


def test_non_utf8_bytes_under_a_text_name_are_still_a_blob() -> None:
    store = FakeStore([("legacy.txt", b"\xff\xfe\x00bad", 5)])

    (result,) = _results(list(_connector(store).read_incremental(None)))

    assert result.envelope.payload is None
    assert result.envelope.blob_ref == f"s3://{BUCKET}/legacy.txt"


def test_objects_are_read_in_cursor_order_not_listing_order() -> None:
    store = FakeStore(
        [
            ("b.csv", b"b", 2_000),
            ("a.csv", b"a", 1_000),
            ("c.csv", b"c", 2_000),
        ]
    )

    assert _connector(store).discover() == ["a.csv", "b.csv", "c.csv"]
    items = list(_connector(store).read_incremental(None))
    assert [result.envelope.source_uri for result in _results(items)] == [
        "a.csv",
        "b.csv",
        "c.csv",
    ]


def test_a_resumed_run_skips_everything_at_or_before_the_cursor() -> None:
    store = FakeStore(
        [("a.csv", b"a", 1), ("b.csv", b"b", 2), ("c.csv", b"c", 3)],
    )
    first = _results(list(_connector(store).read_incremental(None)))
    assert [result.envelope.source_uri for result in first] == ["a.csv", "b.csv", "c.csv"]

    resumed = _results(list(_connector(store).read_incremental(first[1].cursor)))

    assert [result.envelope.source_uri for result in resumed] == ["c.csv"]


def test_a_changed_object_is_picked_up_after_the_cursor_and_an_unchanged_one_is_not() -> None:
    before = FakeStore([("a.csv", b"a", 1), ("b.csv", b"b", 2)])
    cursor = _results(list(_connector(before).read_incremental(None)))[-1].cursor

    after = FakeStore([("a.csv", b"a2", 3), ("b.csv", b"b", 2)])
    changed = _results(list(_connector(after).read_incremental(cursor)))

    assert [result.envelope.source_uri for result in changed] == ["a.csv"]
    assert changed[0].envelope.content_hash == sha256_hex(b"a2")


def test_a_read_failure_is_a_record_error_and_the_run_continues() -> None:
    store = FakeStore(
        [("a.csv", b"a", 1), ("b.csv", b"b", 2), ("c.csv", b"c", 3)],
        failing=frozenset({"b.csv"}),
    )

    items = list(_connector(store).read_incremental(None))

    assert isinstance(items[1], RecordError)
    assert items[1].source_uri == "b.csv"
    assert "could not read object" in items[1].error
    assert items[1].cursor == mark_text((2, "b.csv"))
    assert [item.envelope.source_uri for item in items if isinstance(item, ReadResult)] == [
        "a.csv",
        "c.csv",
    ]


def test_a_connector_without_principals_is_refused() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        S3Connector(
            FakeStore([]),
            acl_principals=(),
            load_id="load-1",
            ingested_at=INGESTED,
        )


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, amt: int | None = None) -> bytes:
        return self._data if amt is None else self._data[:amt]


class FakeS3Client:
    """Serves listing pages by continuation token, and objects by key."""

    def __init__(
        self,
        pages: list[list[dict[str, Any]]],
        bodies: dict[str, bytes] | None = None,
        *,
        list_error: Exception | None = None,
        get_error: Exception | None = None,
        put_error: Exception | None = None,
    ) -> None:
        self._pages = pages
        self._bodies = bodies or {}
        self._list_error = list_error
        self._get_error = get_error
        self._put_error = put_error
        self.list_calls: list[dict[str, Any]] = []
        self.put_calls: list[dict[str, Any]] = []

    def list_objects_v2(self, **request: Any) -> dict[str, Any]:
        self.list_calls.append(request)
        if self._list_error is not None:
            raise self._list_error
        index = int(request.get("ContinuationToken", "0"))
        is_last = index == len(self._pages) - 1
        page: dict[str, Any] = {"Contents": self._pages[index], "IsTruncated": not is_last}
        if not is_last:
            page["NextContinuationToken"] = str(index + 1)
        return page

    def get_object(self, **request: Any) -> dict[str, Any]:
        if self._get_error is not None:
            raise self._get_error
        return {"Body": FakeBody(self._bodies[str(request["Key"])])}

    def put_object(self, **request: Any) -> dict[str, Any]:
        if self._put_error is not None:
            raise self._put_error
        self.put_calls.append(request)
        return {}


def _entry(key: str, when: datetime, etag: str = '"abc123"') -> dict[str, Any]:
    return {"Key": key, "ETag": etag, "LastModified": when}


def test_boto3_listing_follows_every_page_and_strips_etag_quotes() -> None:
    first_moment = datetime(2026, 11, 2, 9, 0, 0, 500_000, tzinfo=UTC)
    client = FakeS3Client(
        pages=[
            [_entry("demo/a.csv", first_moment)],
            [_entry("demo/b.csv", datetime(2026, 11, 3, tzinfo=UTC), etag='"ff00"')],
        ]
    )

    listed = Boto3Store(client, bucket=BUCKET, prefix="demo/").listing()

    assert [obj.key for obj in listed] == ["demo/a.csv", "demo/b.csv"]
    assert listed[0].etag == "abc123"
    assert listed[1].etag == "ff00"
    # Exact to the nanosecond: 2026-11-02 09:00:00.5 UTC.
    assert listed[0].last_modified_ns == 1_793_610_000_500_000_000
    assert [call.get("ContinuationToken") for call in client.list_calls] == [None, "1"]
    assert all(call["Prefix"] == "demo/" for call in client.list_calls)


def test_boto3_read_returns_the_object_bytes() -> None:
    client = FakeS3Client(pages=[[]], bodies={"demo/a.csv": b"a,b\n1,2\n"})
    assert Boto3Store(client, bucket=BUCKET).read("demo/a.csv") == b"a,b\n1,2\n"


def test_boto3_read_errors_become_store_errors_without_the_secret_text() -> None:
    denied = {"Error": {"Code": "AccessDenied", "Message": "secret detail"}}
    error = ClientError(denied, "GetObject")
    store = Boto3Store(FakeS3Client(pages=[[]], get_error=error), bucket=BUCKET)

    with pytest.raises(StoreError, match="read failed: ClientError") as raised:
        store.read("demo/a.csv")
    assert "secret detail" not in str(raised.value)


def test_boto3_listing_errors_become_store_errors() -> None:
    store = Boto3Store(FakeS3Client(pages=[[]], list_error=BotoCoreError()), bucket=BUCKET)
    with pytest.raises(StoreError, match="listing failed: BotoCoreError"):
        store.listing()


def test_put_writes_the_object_and_a_failure_is_a_store_error() -> None:
    client = FakeS3Client(pages=[[]])
    Boto3Store(client, bucket=BUCKET).put("demo/x.csv", b"payload")
    assert client.put_calls == [{"Bucket": BUCKET, "Key": "demo/x.csv", "Body": b"payload"}]

    failing = Boto3Store(FakeS3Client(pages=[[]], put_error=BotoCoreError()), bucket=BUCKET)
    with pytest.raises(StoreError, match="write failed: BotoCoreError"):
        failing.put("demo/x.csv", b"payload")


def test_the_connector_over_boto3_reads_text_and_reports_its_location() -> None:
    when = datetime(2026, 11, 2, tzinfo=UTC)
    client = FakeS3Client(
        pages=[[_entry("demo/orders.csv", when), _entry("demo/scan.bin", when)]],
        bodies={"demo/orders.csv": b"id\n1\n", "demo/scan.bin": b"\xff\x00"},
    )
    connector = S3Connector(
        Boto3Store(client, bucket=BUCKET, prefix="demo/"),
        acl_principals=ACL,
        load_id="load-1",
        ingested_at=INGESTED,
    )

    results = _results(list(connector.read_incremental(None)))

    assert results[0].envelope.payload == {"text": "id\n1\n"}
    assert results[1].envelope.blob_ref == f"s3://{BUCKET}/demo/scan.bin"
    assert results[0].envelope.modified_at == when
