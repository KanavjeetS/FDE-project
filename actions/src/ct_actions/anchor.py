"""The hash-chain anchor (PHASE_5_PLAN A10; gate G5.8). A failed anchor never blocks an action.

Once an hour, or on demand (`python -m ct_actions.anchor`), the head hash, the record count and the
time go to the bucket as `{head_hash, count, ts}`. The object is written with Object Lock retention
(COMPLIANCE) when the store accepts it; the retention is read back, before the row is recorded
as `locked`. When the store refuses Object Lock, the object is written plainly and the row says
`unsupported`. When no write succeeds at all, nothing is recorded and the failure is logged with a
fixed message. The S3 part never raises into the caller; a database error still does, because it is
an operator fault. A missing bucket is created first (with Object Lock when the store takes it).
The S3 client is pinned to the `default` profile with explicit keys, so an AWS_PROFILE of the shell
that names no profile cannot make every anchor "not stored" (C6).
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, Protocol, cast

import psycopg

from ct_actions.audit import canonical_json
from ct_actions.audit_writer import AUDIT_LOCK_KEY
from ct_actions.config import Settings, require_value

Connection = psycopg.Connection[tuple[object, ...]]
LockState = Literal["locked", "unsupported"]
log = logging.getLogger("ct_actions.anchor")
STORE_FAILED: Final = "anchor object could not be written"


class AnchorStoreError(Exception):
    """No copy of the anchor reached the store. The message is fixed and carries no store detail."""


class ObjectStore(Protocol):
    def put_object(self, **kwargs: Any) -> Mapping[str, Any]: ...

    def head_object(self, *, Bucket: str, Key: str) -> Mapping[str, Any]: ...

    def head_bucket(self, *, Bucket: str) -> Mapping[str, Any]: ...

    def create_bucket(self, **kwargs: Any) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class Stored:
    lock_state: LockState
    retain_until: datetime | None


@dataclass(frozen=True)
class AnchorResult:
    stored: bool
    store_key: str | None
    head_hash: str | None
    record_count: int
    lock_state: LockState | None = None
    retain_until: datetime | None = None


def build_body(head_hash: str, count: int, ts: datetime) -> bytes:
    """The anchor object: canonical JSON of the head hash, the record count and the UTC time."""
    return canonical_json({"head_hash": head_hash, "count": count, "ts": ts}).encode("utf-8")


def store_anchor(
    client: ObjectStore,
    bucket: str,
    key: str,
    body: bytes,
    retain_until: datetime,
) -> Stored:
    """Write `body` under `key`, locked when the store accepts Object Lock (read back).

    Raises AnchorStoreError only when no write at all succeeded.
    """
    _ensure_bucket(client, bucket)
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=retain_until,
        )
    except Exception:
        return _plain_put(client, bucket, key, body)
    retained = _read_retention(client, bucket, key)
    if retained is not None:
        return Stored(lock_state="locked", retain_until=retained)
    return Stored(lock_state="unsupported", retain_until=None)


def _ensure_bucket(client: ObjectStore, bucket: str) -> None:
    """Create the bucket when it is missing: with Object Lock if the store accepts the flag, else
    plainly. A failure here is not raised; the put that follows reports the outcome."""
    if _attempt(lambda: client.head_bucket(Bucket=bucket)):
        return
    if _attempt(lambda: client.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)):
        return
    if not _attempt(lambda: client.create_bucket(Bucket=bucket)):
        log.warning("anchor bucket could not be created")


def _attempt(call: Callable[[], object]) -> bool:
    """True when the store call returned; a store error is not raised (the caller decides)."""
    try:
        call()
    except Exception:
        return False
    return True


def _plain_put(client: ObjectStore, bucket: str, key: str, body: bytes) -> Stored:
    try:
        client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
    except Exception:
        raise AnchorStoreError(STORE_FAILED) from None
    return Stored(lock_state="unsupported", retain_until=None)


def _read_retention(client: ObjectStore, bucket: str, key: str) -> datetime | None:
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except Exception:
        return None
    until = head.get("ObjectLockRetainUntilDate")
    if head.get("ObjectLockMode") == "COMPLIANCE" and isinstance(until, datetime):
        return until
    return None


def run(
    conn: Connection,
    settings: Settings,
    *,
    client: ObjectStore | None = None,
    now: datetime | None = None,
) -> AnchorResult:
    """Anchor the current head of the chain. Reads head and count under the audit lock, so they
    agree, then writes the object and, if it was stored, one row of ops.anchor."""
    stamp = (now if now is not None else datetime.now(UTC)).astimezone(UTC)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK_KEY,))
        row = conn.execute(
            "SELECT (SELECT hash FROM ont.audit_record ORDER BY created_at DESC, id DESC LIMIT 1),"
            " (SELECT count(*) FROM ont.audit_record)"
        ).fetchone()
    if row is None or row[0] is None:
        log.info("anchor skipped: the audit chain is empty")
        return AnchorResult(stored=False, store_key=None, head_hash=None, record_count=0)
    head = str(row[0])
    count = int(row[1])  # type: ignore[call-overload]
    key = f"anchors/{stamp:%Y%m%dT%H%M%SZ}.json"
    body = build_body(head, count, stamp)
    retain = stamp + timedelta(days=settings.anchor_retention_days)
    try:
        store: ObjectStore = client if client is not None else _s3_client(settings)
        stored = store_anchor(store, settings.s3_bucket, key, body, retain)
    except Exception:
        log.warning("anchor not stored for key %s", key)
        return AnchorResult(stored=False, store_key=key, head_hash=head, record_count=count)
    with conn.transaction():
        conn.execute(
            "INSERT INTO ops.anchor (head_hash, record_count, anchored_at, store_key, lock_state,"
            " retain_until) VALUES (%s, %s, %s, %s, %s, %s)",
            (head, count, stamp, key, stored.lock_state, stored.retain_until),
        )
    log.info("anchor stored key %s lock_state %s", key, stored.lock_state)
    return AnchorResult(
        stored=True,
        store_key=key,
        head_hash=head,
        record_count=count,
        lock_state=stored.lock_state,
        retain_until=stored.retain_until,
    )


def _s3_client(settings: Settings) -> ObjectStore:
    import boto3  # type: ignore[import-untyped]  # boto3 ships no type hints
    from botocore.config import Config  # type: ignore[import-untyped]  # no stubs
    from botocore.configprovider import ConstantProvider  # type: ignore[import-untyped]
    from botocore.session import Session  # type: ignore[import-untyped]

    # This endpoint uses explicit S3-compatible credentials. Disable ambient profile
    # selection on this private session only. Forcing "default" requires a file-backed
    # profile on pristine hosts, even when credentials are supplied explicitly.
    local = Session()
    local.get_component("config_store").set_config_provider("profile", ConstantProvider(None))
    session = boto3.session.Session(botocore_session=local)
    client: Any = session.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        config=Config(s3={"addressing_style": "path"}),
    )
    return cast(ObjectStore, client)


def main(argv: Sequence[str] | None = None) -> int:
    """Anchor the chain once and print the result (no key, no secret)."""
    from ct_actions.db import connect_actions

    parser = argparse.ArgumentParser(prog="python -m ct_actions.anchor")
    parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    require_value(settings.s3_bucket, "S3_BUCKET")
    conn = connect_actions(settings)
    try:
        result = run(conn, settings)
    finally:
        conn.close()
    print(
        f"stored={result.stored} key={result.store_key} lock={result.lock_state}"
        f" count={result.record_count} head={result.head_hash}"
    )
    return 0 if result.stored else 1


if __name__ == "__main__":
    raise SystemExit(main())
