"""G5.8 anchor: the hash-chain head is written to the bucket. If the store supports Object Lock the
retention is verified; if not, the lock state is recorded as unsupported (ADR-20 states the
deviation). Either outcome passes, and the recorded state is what the gate reports."""

from __future__ import annotations

from datetime import datetime

import pytest

from ct_actions import anchor
from ct_actions.anchor import _s3_client
from gate5.gate5_support import Live

LOCK_STATES = frozenset({"locked", "unsupported"})


def test_g5_8_the_chain_head_is_anchored_and_the_lock_state_is_recorded(live: Live, conn) -> None:
    if not live.settings.s3_endpoint or not live.settings.s3_bucket:
        pytest.skip("S3_ENDPOINT and S3_BUCKET are not set: the anchor cannot be written")

    result = anchor.run(conn, live.settings)
    conn.commit()
    assert result.stored, "the anchor was stored"
    assert result.store_key and result.head_hash
    assert result.lock_state in LOCK_STATES, f"the lock state is recorded: {result.lock_state}"

    client = _s3_client(live.settings)
    head = client.head_object(Bucket=live.settings.s3_bucket, Key=str(result.store_key))
    assert head.get("ContentLength", 0) > 0, "the anchor object is in the bucket"

    (row,) = conn.execute(
        "SELECT head_hash, record_count, lock_state FROM ops.anchor WHERE store_key = %s",
        (result.store_key,),
    ).fetchall()
    conn.commit()
    assert row[0] == result.head_hash
    assert row[2] == result.lock_state

    if result.lock_state == "locked":
        mode = head.get("ObjectLockMode")
        until = head.get("ObjectLockRetainUntilDate")
        assert mode == "COMPLIANCE", "Object Lock is in compliance mode"
        assert isinstance(until, datetime) and until > datetime.now(until.tzinfo)
    else:
        print(f"G5.8 lock state recorded as unsupported for {result.store_key}")
