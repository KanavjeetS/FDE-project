"""The hash-chain anchor (PHASE_5_PLAN A10; gate G5.8). It never blocks an action.

The S3 part is tested against a scripted client with no network. The live part writes the head
into ops.anchor on the scratch database (skipped without CT_ACTIONS_SCRATCH=1).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from scratch import ENABLED, ORG_ID, SKIP_REASON

from ct_actions.anchor import AnchorStoreError, _s3_client, build_body, store_anchor
from ct_actions.config import Settings
from ct_actions.db import connect_actions

T0 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
RETAIN = T0 + timedelta(days=30)
HEAD = "ab" * 32
LIVE = pytest.mark.skipif(not ENABLED, reason=SKIP_REASON)
STORE_DETAIL = "store-internal-detail-XYZ"


class FakeS3:
    """A scripted client: `lock_refused` rejects Object Lock puts, `plain_down` rejects all,
    `bucket_exists` False makes the bucket missing, and `lock_bucket_refused` rejects the
    Object Lock flag at bucket creation."""

    def __init__(
        self,
        *,
        lock_refused: bool = False,
        plain_down: bool = False,
        head_ok: bool = True,
        bucket_exists: bool = True,
        lock_bucket_refused: bool = False,
    ):
        self.lock_refused = lock_refused
        self.plain_down = plain_down
        self.head_ok = head_ok
        self.bucket_exists = bucket_exists
        self.lock_bucket_refused = lock_bucket_refused
        self.created: list[dict[str, Any]] = []
        self.puts: list[dict[str, Any]] = []
        self.last_retain: datetime | None = None

    def head_bucket(self, *, Bucket: str) -> Mapping[str, Any]:
        if not self.bucket_exists:
            raise RuntimeError("NoSuchBucket")
        return {}

    def create_bucket(self, **kwargs: Any) -> Mapping[str, Any]:
        if "ObjectLockEnabledForBucket" in kwargs and self.lock_bucket_refused:
            raise RuntimeError("InvalidRequest: object lock is not supported")
        self.created.append(kwargs)
        self.bucket_exists = True
        return {}

    def put_object(self, **kwargs: Any) -> Mapping[str, Any]:
        locked = "ObjectLockMode" in kwargs
        if locked and self.lock_refused:
            raise RuntimeError(f"InvalidRequest: {STORE_DETAIL}")
        if not locked and self.plain_down:
            raise RuntimeError(f"connection refused: {STORE_DETAIL}")
        self.puts.append(kwargs)
        if locked:
            self.last_retain = kwargs["ObjectLockRetainUntilDate"]
        return {}

    def head_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]:
        if not self.head_ok or self.last_retain is None:
            return {}
        return {"ObjectLockMode": "COMPLIANCE", "ObjectLockRetainUntilDate": self.last_retain}


def test_the_body_is_canonical_json_of_head_count_and_time() -> None:
    body = build_body(HEAD, 3, T0)
    assert json.loads(body) == {"head_hash": HEAD, "count": 3, "ts": "2026-12-19T10:00:00Z"}
    assert body == build_body(HEAD, 3, T0)


def test_an_object_lock_the_store_accepts_is_read_back_and_recorded_as_locked() -> None:
    client = FakeS3()
    stored = store_anchor(client, "ct-anchors", "anchors/x.json", build_body(HEAD, 3, T0), RETAIN)
    assert stored.lock_state == "locked"
    assert stored.retain_until == RETAIN
    put = client.puts[0]
    assert put["Bucket"] == "ct-anchors"
    assert put["Key"] == "anchors/x.json"
    assert put["ObjectLockMode"] == "COMPLIANCE"
    assert put["ObjectLockRetainUntilDate"] == RETAIN
    assert put["ContentType"] == "application/json"


def test_a_store_that_refuses_object_lock_gets_a_plain_put_and_is_unsupported() -> None:
    client = FakeS3(lock_refused=True)
    stored = store_anchor(client, "ct-anchors", "anchors/y.json", build_body(HEAD, 1, T0), RETAIN)
    assert stored.lock_state == "unsupported"
    assert stored.retain_until is None
    assert "ObjectLockMode" not in client.puts[0]


def test_a_lock_that_reads_back_without_retention_is_unsupported() -> None:
    client = FakeS3(head_ok=False)
    stored = store_anchor(client, "ct-anchors", "anchors/z.json", build_body(HEAD, 1, T0), RETAIN)
    assert stored.lock_state == "unsupported"


def test_a_total_store_failure_raises_a_fixed_message_without_store_detail() -> None:
    with pytest.raises(AnchorStoreError) as info:
        store_anchor(
            FakeS3(lock_refused=True, plain_down=True),
            "ct-anchors",
            "anchors/w.json",
            build_body(HEAD, 1, T0),
            RETAIN,
        )
    assert STORE_DETAIL not in str(info.value)


# Live: the head of the scratch chain, written to ops.anchor.


@pytest.fixture
def app_conn(live_settings: Settings) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    conn = connect_actions(replace(live_settings))
    try:
        yield conn
    finally:
        conn.close()


@LIVE
def test_live_run_records_the_head_and_the_lock_state(
    app_conn: psycopg.Connection[tuple[object, ...]], live_settings: Settings
) -> None:
    from ct_actions.anchor import run
    from ct_actions.audit_writer import append

    action_id = "act.ct.anchor-live"
    app_conn.execute(
        "INSERT INTO ont.action (id, _src_system, _src_record_id, _load_id, _loaded_at, _ont_hash,"
        " org_id, action_type, state, requester_id, approver_id, ai_assisted, target_key)"
        " VALUES (%s, 'ct', %s, 'ct-actions', now(), repeat('a', 64), %s, 'hold_invoice',"
        " 'REFUSED', 'ana.clerk', NULL, false, 'PINV-ANCHOR') ON CONFLICT DO NOTHING",
        (action_id, action_id, ORG_ID),
    )
    app_conn.commit()
    with app_conn.transaction():
        append(app_conn, action_id, {"kind": "refusal", "decision": "role_missing"})

    result = run(app_conn, live_settings, client=FakeS3(lock_refused=True), now=T0)
    assert result.stored
    assert result.lock_state == "unsupported"
    row = app_conn.execute(
        "SELECT head_hash, record_count, lock_state FROM ops.anchor WHERE store_key = %s",
        (result.store_key,),
    ).fetchone()
    app_conn.commit()
    assert row is not None
    assert row[0] == result.head_hash
    assert row[2] == "unsupported"


@LIVE
def test_a_total_failure_writes_no_row_and_does_not_raise(
    app_conn: psycopg.Connection[tuple[object, ...]], live_settings: Settings
) -> None:
    from ct_actions.anchor import run

    before = app_conn.execute("SELECT count(*) FROM ops.anchor").fetchone()
    app_conn.commit()
    result = run(
        app_conn,
        live_settings,
        client=FakeS3(lock_refused=True, plain_down=True),
        now=T0 + timedelta(minutes=1),
    )
    after = app_conn.execute("SELECT count(*) FROM ops.anchor").fetchone()
    app_conn.commit()
    assert not result.stored
    assert before == after


# --- C6: a missing bucket is created, a refused Object Lock flag is retried plain, and the S3
# client does not read an AWS profile that does not exist (the cause of "anchor not stored").


def test_a_missing_bucket_is_created_before_the_anchor_is_written() -> None:
    client = FakeS3(bucket_exists=False)
    stored = store_anchor(client, "ct-anchors", "anchors/m.json", build_body(HEAD, 2, T0), RETAIN)
    assert client.created and client.created[0]["Bucket"] == "ct-anchors"
    assert stored.lock_state == "locked"
    assert len(client.puts) == 1


def test_a_bucket_that_refuses_the_lock_flag_is_created_plain_and_the_anchor_is_unsupported() -> (
    None
):
    client = FakeS3(bucket_exists=False, lock_bucket_refused=True, lock_refused=True)
    stored = store_anchor(client, "ct-anchors", "anchors/n.json", build_body(HEAD, 2, T0), RETAIN)
    assert len(client.created) == 1
    assert "ObjectLockEnabledForBucket" not in client.created[0]
    assert stored.lock_state == "unsupported"


def test_the_s3_client_ignores_an_aws_profile_that_does_not_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_PROFILE", "ct-profile-that-does-not-exist")
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    settings = Settings(
        s3_endpoint="http://127.0.0.1:9",
        s3_bucket="ct-anchors",
        s3_access_key="anchor-test-key",
        s3_secret_key="anchor-test-secret",  # noqa: S106 (a test value, not a credential)
    )
    client = _s3_client(settings)
    assert hasattr(client, "put_object")
