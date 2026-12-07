"""Live check of the envelope sink against Postgres (Phase 1, task 1.8; ACL sync from the review).

Each test runs inside one transaction that is rolled back at the end, so the dev database keeps no
probe rows. Needs `make up-core` first.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime

import psycopg
import pytest

from ct_dataplane.envelope import Envelope
from ct_dataplane.sinks import SqlEnvelopeSink


class _InTransaction:
    """The SqlExecutor shape the sink needs, on a connection that is never committed."""

    def __init__(self, conn: psycopg.Connection[tuple[object, ...]]) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[object] = ()) -> list[tuple[object, ...]]:
        with self._conn.cursor() as cursor:
            cursor.execute(sql, params)
            if cursor.description is None:
                return []
            return [tuple(row) for row in cursor.fetchall()]


@pytest.fixture
def transaction(settings: dict[str, str]) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    conn: psycopg.Connection[tuple[object, ...]] = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _envelope(uri: str, digest: str, principals: tuple[str, ...]) -> Envelope:
    return Envelope(
        source_system="tabular",
        source_uri=uri,
        content_hash=digest,
        mime_type="text/csv",
        ingested_at=datetime.now(UTC),
        load_id="probe",
        source_version="1",
        modified_at=None,
        acl_principals=principals,
        payload={"columns": ["a"], "rows": []},
    )


def _stored_principals(
    conn: psycopg.Connection[tuple[object, ...]], uri: str, digest: str
) -> list[object]:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT a.principal FROM raw.manifest_acl AS a "
            "JOIN raw.manifest AS m ON m.manifest_id = a.manifest_id "
            "WHERE m.source_uri = %s AND m.content_hash = %s ORDER BY a.principal",
            (uri, digest),
        )
        return [row[0] for row in cursor.fetchall()]


def test_a_known_version_takes_the_sources_current_permissions(
    transaction: psycopg.Connection[tuple[object, ...]],
) -> None:
    sink = SqlEnvelopeSink(_InTransaction(transaction))
    digest = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    uri = f"probe-{uuid.uuid4().hex}.csv"

    assert sink.accept(_envelope(uri, digest, ("group:east", "group:finance"))) is True
    assert _stored_principals(transaction, uri, digest) == ["group:east", "group:finance"]

    # Same bytes, permissions tightened at the source: east is removed, nothing else is kept.
    assert sink.accept(_envelope(uri, digest, ("group:finance",))) is False
    assert _stored_principals(transaction, uri, digest) == ["group:finance"]

    # Permissions widened at the source: the new principal is added.
    assert sink.accept(_envelope(uri, digest, ("group:finance", "group:hr"))) is False
    assert _stored_principals(transaction, uri, digest) == ["group:finance", "group:hr"]
