"""Tests for the Envelope (Phase 1, task 1.1; DESIGN section 11 and BUILD_PLAN Phase 1).

Every connector emits one Envelope per source version. Invalid envelopes must fail at
construction, so a bad connector cannot write a record the rest of the pipeline trusts.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import pytest

from ct_dataplane.envelope import Envelope, hash_text, sha256_hex

SHA_ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
INGESTED = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def make(**overrides: object) -> Envelope:
    fields: dict[str, object] = {
        "source_system": "s3",
        "source_uri": "s3://ct-raw/invoices/2026-11.csv",
        "content_hash": SHA_ABC,
        "mime_type": "text/csv",
        "ingested_at": INGESTED,
        "load_id": "load-001",
        "payload": {"rows": 3},
    }
    fields.update(overrides)
    return Envelope(**fields)  # type: ignore[arg-type]


def test_sha256_hex_matches_the_known_vector() -> None:
    assert sha256_hex(b"abc") == SHA_ABC


def test_hash_text_ignores_line_ending_and_trailing_space_differences() -> None:
    unix = "PO 1\nqty 30\n"
    windows = "PO 1  \r\nqty 30\r\n"
    assert hash_text(unix) == hash_text(windows)


def test_hash_text_keeps_real_differences() -> None:
    # "30 days" against "60 days" must never hash the same (the dirt is data, DESIGN section 1).
    assert hash_text("net 30 days") != hash_text("net 60 days")


def test_a_valid_envelope_keeps_every_field() -> None:
    env = make(
        source_version='"etag-1"',
        modified_at=datetime(2026, 11, 30, 12, 0, tzinfo=UTC),
        acl_principals=["group:ap", "user:alice"],
    )
    assert env.source_system == "s3"
    assert env.source_version == '"etag-1"'
    assert env.modified_at == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert env.acl_principals == ("group:ap", "user:alice")
    assert env.payload == {"rows": 3}
    assert env.blob_ref is None


def test_envelope_is_frozen() -> None:
    env = make()
    with pytest.raises(dataclasses.FrozenInstanceError):
        env.load_id = "other"  # type: ignore[misc]


def test_acl_is_copied_so_later_changes_to_the_input_do_not_leak() -> None:
    principals = ["user:alice"]
    env = make(acl_principals=principals)
    principals.append("user:mallory")
    assert env.acl_principals == ("user:alice",)


def test_acl_is_sorted_and_deduplicated_for_determinism() -> None:
    env = make(acl_principals=["user:bob", "group:ap", "user:bob"])
    assert env.acl_principals == ("group:ap", "user:bob")


def test_payload_is_copied_so_later_changes_to_the_input_do_not_leak() -> None:
    source = {"rows": 3}
    env = make(payload=source)
    source["rows"] = 99
    assert env.payload == {"rows": 3}


def test_a_blob_reference_is_accepted_instead_of_a_payload() -> None:
    env = make(payload=None, blob_ref="s3://ct-raw/blobs/abc")
    assert env.blob_ref == "s3://ct-raw/blobs/abc"
    assert env.payload is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"source_system": "S3 Bucket"}, "source_system"),
        ({"source_system": ""}, "source_system"),
        ({"source_uri": ""}, "source_uri"),
        ({"source_uri": "  s3://x  "}, "source_uri"),
        ({"content_hash": "ABC"}, "content_hash"),
        ({"content_hash": SHA_ABC.upper()}, "content_hash"),
        ({"mime_type": "csv"}, "mime_type"),
        ({"mime_type": "text/csv; charset=utf-8"}, "mime_type"),
        ({"load_id": ""}, "load_id"),
        ({"ingested_at": datetime(2026, 12, 5, 9, 0)}, "ingested_at"),
        ({"modified_at": datetime(2026, 12, 5, 9, 0)}, "modified_at"),
        ({"source_version": ""}, "source_version"),
        ({"acl_principals": ["user:alice", ""]}, "acl_principals"),
        ({"payload": None, "blob_ref": None}, "exactly one"),
        ({"payload": {"rows": 3}, "blob_ref": "s3://x"}, "exactly one"),
        ({"payload": None, "blob_ref": ""}, "blob_ref"),
    ],
)
def test_invalid_fields_are_rejected_at_construction(
    overrides: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        make(**overrides)
