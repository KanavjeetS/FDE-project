# Scoped PostgreSQL physical recovery rehearsal

A new native PostgreSQL instance is initialized with ephemeral credentials and only an authenticated
loopback listener. The test runs the real migration files; it creates no clients, data dependencies,
or external connections. It starts a separate verified physical backup using pg_basebackup and
pg_verifybackup. A corrupted copy fails verification while the original remains recoverable.

Alice and Bob share a group but have distinct scopes. The real DbAnswerCache and PgAuditSink write
two independent cache entries and an append-only audit record. A digest covers actual generation,
cache and audit rows, relevant role attributes and all knowledge policies. It excludes credentials.
The source's subsequent committed writes are confirmed across a clean restart. Stopping the source
and starting the verified backup on a new port reproduces the checkpoint digest exactly; the
post-checkpoint writes are intentionally absent, and a fresh authorized generation advance rejects
stale puts. Cross-scope read, forged inserts, reader audit deletion and owner audit mutation are
checked, including after restoring. New authorized cache and audit writes survive a second restart.
The backup and all disposable credentials are removed on completion.

Run with PostgreSQL client/server and pgvector installed:

```bash
CT_KL_RECOVERY_NATIVE=1 uv run --locked pytest -qs knowledge/tests/test_native_recovery.py
```

Normally the test requires pg_trgm. The explicitly limited local engine check may additionally set
CT_KL_RECOVERY_ALLOW_NO_TRGM=1. This removes only the unavailable initialization extension, not any
migration, assertion, or policy. The local native receipt is `native-scoped-recovery.json`. The
actual run passed on PostgreSQL 16.2 and pgvector 0.6.2; no staging or deployed-system rollback,
replication SLA, RPO, or RTO is claimed. Neither the verified backup nor password-file contents
are committed. A first authoring run stopped on an incorrect test-only column name; the successful
run used the real answer_id primary key and the expanded cross-scope forged-insert assertion.
