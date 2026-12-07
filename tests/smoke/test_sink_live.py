"""Live check of the envelope sink against Postgres (Phase 1, task 1.8; ADR-12).

Each test runs inside one transaction that is rolled back at the end, so the dev database keeps no
probe rows. Needs `make up-core` first.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

import psycopg

from ct_dataplane.cursor import SqlExecutor
from ct_dataplane.envelope import Envelope
from ct_dataplane.sinks import SqlEnvelopeSink

Conn = psycopg.Connection[tuple[object, ...]]


def _envelope(
    uri: str, digest: str, principals: tuple[str, ...], modified: datetime | None = None
) -> Envelope:
    return Envelope(
        source_system="tabular",
        source_uri=uri,
        content_hash=digest,
        mime_type="text/csv",
        ingested_at=datetime.now(UTC),
        load_id="probe",
        source_version="1",
        modified_at=modified,
        acl_principals=principals,
        payload={"columns": ["a"], "rows": []},
    )


def _as_ingest(conn: Conn) -> None:
    conn.execute("SET ROLE ct_ingest")


def _as_owner(conn: Conn) -> None:
    conn.execute("RESET ROLE")


def _location_principals(conn: Conn, uri: str) -> list[object]:
    _as_owner(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT principal FROM raw.location_acl WHERE source_uri = %s ORDER BY principal",
            (uri,),
        )
        found = [row[0] for row in cursor.fetchall()]
    _as_ingest(conn)
    return found


def _audit(conn: Conn, uri: str) -> list[tuple[object, ...]]:
    _as_owner(conn)
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT change, principal FROM raw.acl_audit WHERE source_uri = %s "
            "ORDER BY acl_audit_id",
            (uri,),
        )
        found = [tuple(row) for row in cursor.fetchall()]
    _as_ingest(conn)
    return found


def test_the_location_permissions_follow_the_source_for_known_and_new_versions(
    transaction: Conn, executor: SqlExecutor
) -> None:
    _as_ingest(transaction)
    sink = SqlEnvelopeSink(executor)
    digest = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    uri = f"probe-{uuid.uuid4().hex}.csv"

    assert sink.accept(_envelope(uri, digest, ("group:east", "group:finance"))) is True
    assert _location_principals(transaction, uri) == ["group:east", "group:finance"]

    # Same bytes, permissions tightened at the source: east is removed. Not a new version.
    assert sink.accept(_envelope(uri, digest, ("group:finance",))) is False
    assert _location_principals(transaction, uri) == ["group:finance"]

    # Permissions widened at the source: hr is added.
    assert sink.accept(_envelope(uri, digest, ("group:finance", "group:hr"))) is False
    assert _location_principals(transaction, uri) == ["group:finance", "group:hr"]


def test_every_grant_and_revocation_is_audited(transaction: Conn, executor: SqlExecutor) -> None:
    _as_ingest(transaction)
    sink = SqlEnvelopeSink(executor)
    uri = f"probe-{uuid.uuid4().hex}.csv"
    first = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    later = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    sink.accept(
        _envelope(uri, first, ("group:east", "group:finance"), datetime(2026, 11, 1, tzinfo=UTC))
    )
    sink.accept(_envelope(uri, later, ("group:finance",), datetime(2026, 12, 1, tzinfo=UTC)))

    assert _audit(transaction, uri) == [
        ("granted", "group:east"),
        ("granted", "group:finance"),
        ("revoked", "group:east"),
    ]


def test_an_older_envelope_does_not_change_the_permissions_it_is_behind(
    transaction: Conn, executor: SqlExecutor
) -> None:
    _as_ingest(transaction)
    sink = SqlEnvelopeSink(executor)
    uri = f"probe-{uuid.uuid4().hex}.csv"
    newer = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    older = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    sink.accept(_envelope(uri, newer, ("group:finance",), datetime(2026, 12, 1, tzinfo=UTC)))

    # A replay of an older version that still lists east must not grant east back.
    stale = _envelope(
        uri, older, ("group:east", "group:finance"), datetime(2026, 11, 1, tzinfo=UTC)
    )
    assert sink.accept(stale) is True
    assert _location_principals(transaction, uri) == ["group:finance"]
