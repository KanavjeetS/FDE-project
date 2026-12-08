"""Live check of the row-level security and database roles (Phase 1, task 1.2b; ADR-11, ADR-12).

Each test runs inside one transaction that is rolled back at the end, so the dev database keeps no
probe rows. The ingest and reader roles are reached with SET ROLE, as the service account would.
Needs `make up-core` first.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

import psycopg
import pytest

from ct_dataplane.cursor import SqlExecutor
from ct_dataplane.envelope import Envelope
from ct_dataplane.sinks import SqlEnvelopeSink

Conn = psycopg.Connection[tuple[object, ...]]
T1 = datetime(2026, 11, 1, tzinfo=UTC)
T2 = datetime(2026, 12, 1, tzinfo=UTC)
VERSIONS = "SELECT count(*) FROM raw.manifest WHERE source_uri = %s"
CONTENT = "SELECT count(*) FROM stg.content WHERE content_hash = %s"


def _digest() -> str:
    return hashlib.sha256(uuid.uuid4().bytes).hexdigest()


def _uri() -> str:
    return f"probe-{uuid.uuid4().hex}.csv"


def _envelope(uri: str, digest: str, principals: tuple[str, ...], modified: datetime) -> Envelope:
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


def _write(conn: Conn, executor: SqlExecutor, envelope: Envelope) -> bool:
    conn.execute("SET ROLE ct_ingest")
    try:
        return SqlEnvelopeSink(executor).accept(envelope)
    finally:
        conn.execute("RESET ROLE")


def _read_as(conn: Conn, principals: str | None) -> None:
    conn.execute("SET ROLE ct_reader")
    if principals is not None:
        conn.execute("SELECT set_config('ct.principals', %s, true)", (principals,))


def _count(conn: Conn, sql: str, params: tuple[object, ...]) -> int:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return int(row[0])


def _denied(conn: Conn, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql)


def test_a_reader_sees_a_location_only_when_one_of_its_principals_is_granted(
    transaction: Conn, executor: SqlExecutor
) -> None:
    east, finance = _uri(), _uri()
    _write(transaction, executor, _envelope(east, _digest(), ("group:east",), T1))
    _write(transaction, executor, _envelope(finance, _digest(), ("group:finance",), T1))

    _read_as(transaction, "group:east")
    assert _count(transaction, VERSIONS, (east,)) == 1
    assert _count(transaction, VERSIONS, (finance,)) == 0


def test_with_no_principals_set_a_reader_sees_nothing(
    transaction: Conn, executor: SqlExecutor
) -> None:
    uri = _uri()
    _write(transaction, executor, _envelope(uri, _digest(), ("group:east",), T1))

    _read_as(transaction, None)
    assert _count(transaction, VERSIONS, (uri,)) == 0
    _read_as(transaction, "")
    assert _count(transaction, VERSIONS, (uri,)) == 0


def test_a_revocation_reaches_every_older_version(transaction: Conn, executor: SqlExecutor) -> None:
    uri = _uri()
    _write(transaction, executor, _envelope(uri, _digest(), ("group:east", "group:finance"), T1))
    _write(transaction, executor, _envelope(uri, _digest(), ("group:finance",), T2))

    _read_as(transaction, "group:east")
    assert _count(transaction, VERSIONS, (uri,)) == 0
    _read_as(transaction, "group:finance")
    assert _count(transaction, VERSIONS, (uri,)) == 2


def test_a_stale_replay_does_not_bring_a_revoked_principal_back(
    transaction: Conn, executor: SqlExecutor
) -> None:
    uri = _uri()
    _write(transaction, executor, _envelope(uri, _digest(), ("group:east", "group:finance"), T1))
    _write(transaction, executor, _envelope(uri, _digest(), ("group:finance",), T2))
    replay = _envelope(uri, _digest(), ("group:east", "group:finance"), T1)
    assert _write(transaction, executor, replay) is True

    _read_as(transaction, "group:east")
    assert _count(transaction, VERSIONS, (uri,)) == 0
    _read_as(transaction, "group:finance")
    assert _count(transaction, VERSIONS, (uri,)) == 3


def test_the_content_of_a_location_is_hidden_from_a_principal_that_lost_it(
    transaction: Conn, executor: SqlExecutor
) -> None:
    uri = _uri()
    before, after = _digest(), _digest()
    _write(transaction, executor, _envelope(uri, before, ("group:east", "group:finance"), T1))
    _write(transaction, executor, _envelope(uri, after, ("group:finance",), T2))

    _read_as(transaction, "group:east")
    assert _count(transaction, CONTENT, (before,)) == 0
    _read_as(transaction, "group:finance")
    assert _count(transaction, CONTENT, (before,)) == 1
    assert _count(transaction, CONTENT, (after,)) == 1


def test_a_reader_cannot_write_or_see_the_operational_and_audit_tables(
    transaction: Conn, executor: SqlExecutor
) -> None:
    _read_as(transaction, "group:east")
    _denied(transaction, "DELETE FROM raw.manifest WHERE false")
    _denied(transaction, "SELECT count(*) FROM ops.dead_letter")
    _denied(transaction, "SELECT count(*) FROM ops.cursor")
    _denied(transaction, "SELECT count(*) FROM raw.acl_audit")
    _denied(transaction, "SELECT count(*) FROM raw.location")
    _denied(
        transaction,
        "SELECT raw.accept_version('tabular', 'x', '" + "0" * 64 + "', 'text/csv', NULL, NULL, "
        "now(), 'probe', '{}'::jsonb, NULL, '{}'::text[])",
    )


def test_the_ingest_role_cannot_rewrite_history(transaction: Conn, executor: SqlExecutor) -> None:
    transaction.execute("SET ROLE ct_ingest")
    _denied(transaction, "UPDATE raw.manifest SET load_id = load_id WHERE false")
    _denied(transaction, "DELETE FROM raw.acl_audit WHERE false")
    _denied(transaction, "UPDATE raw.acl_audit SET load_id = load_id WHERE false")


def test_the_ingest_role_changes_permissions_only_through_accept_version(
    transaction: Conn, executor: SqlExecutor
) -> None:
    """Direct writes would skip the audit trail (ADR-14), so the role has none."""
    transaction.execute("SET ROLE ct_ingest")
    _denied(
        transaction,
        "INSERT INTO raw.location_acl (source_system, source_uri, principal, granted_load_id) "
        "VALUES ('tabular', 'x', 'group:x', 'probe')",
    )
    _denied(transaction, "DELETE FROM raw.location_acl WHERE false")
    _denied(transaction, "UPDATE raw.location SET acl_as_of = 'infinity' WHERE false")
    _denied(
        transaction,
        "INSERT INTO raw.acl_audit (source_system, source_uri, principal, change, as_of, load_id) "
        "VALUES ('tabular', 'x', 'group:x', 'granted', now(), 'probe')",
    )
    _denied(transaction, "DELETE FROM raw.manifest_acl WHERE false")
    _denied(transaction, "DELETE FROM stg.content WHERE false")

    # The one write path still works, and still audits.
    uri = _uri()
    assert _write(transaction, executor, _envelope(uri, _digest(), ("group:east",), T1)) is True
