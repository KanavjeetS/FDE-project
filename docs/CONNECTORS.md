# Connectors

Status: **skeleton** (Phase 0, task 0.8). Phase 1 builds every connector to this contract.
Sources: `docs/BUILD_PLAN.md` (Phase 1), `docs/DESIGN.md` (data flow, "Connectors"),
`docs/EXECUTION_PLAN.md` (build order). The `connector-authoring` skill holds the code patterns.

## The envelope

Every connector emits the same record, `Envelope` (`dataplane/src/ct_dataplane/envelope.py`, Phase 1):

| Field | Meaning |
| --- | --- |
| `source_system` | Connector name, for example `s3`, `erpnext`, `gleif` |
| `source_uri` | Where the record came from (object key, table row key, URL, file path) |
| `source_version` | ETag, revision or modified marker; empty when the source has none |
| `content_hash` | SHA-256 of the payload bytes |
| `mime_type` | Payload type |
| `modified_at` | Source modification time, UTC |
| `acl_principals` | Access-control principals on the source record. Never dropped |
| `payload` or `blob_ref` | Inline payload for small records, or a pointer into object storage |
| `ingested_at`, `load_id` | Set by the loader, not the connector |

## The connector protocol

```text
discover() -> Iterable[SourceRef]              list what exists, cheaply (no payload reads)
read_incremental(cursor) -> (Iterable[Envelope], next_cursor)
checkpoint(cursor) -> None                     persist the cursor in ops.cursor
```

Rules every connector follows:

1. **Incremental only.** A run reads from the stored cursor. A full re-scan happens only through an
   explicit backfill command, never by default.
2. **Checkpoint after the batch lands.** `checkpoint` runs after the envelopes are written to `raw`.
   A crash before that point repeats the batch, and the de-duplication step absorbs the repeat.
3. **Never delete copies.** Duplicates are linked by content hash and kept (`stg`), not removed.
4. **Retries with backoff.** Transient errors retry with jittered backoff. A record that still fails
   goes to `ops.dead_letter` with the error and the cursor position. The run continues.
5. **Secrets from the environment only.** No credentials in code, fixtures or logs. `.env` is local.
6. **Keep the ACL.** `acl_principals` is copied as the source gives it. A connector that cannot read
   the ACL records that as a dead-letter reason, not an empty list. Permissions are stored per
   location (ADR-12): the source's current ACL decides who can see a location, and an older
   envelope cannot widen it.
7. **Guard outbound calls.** The REST connector refuses private and link-local addresses (SSRF guard),
   and IPv6 ranges that carry an IPv4 address (NAT64, 6to4). Next links stay on the start origin.
8. **Deletions and back-dated rows (ADR-13).** A source deletion is a dead letter; stored versions are
   kept. A row behind the saved cursor is read only after the connector's `ops.cursor` row is reset.
   A REST `DONE` cursor makes the next run start again at the first page.
9. **Read files safely, one cursor per instance (ADR-14).** Files are read with
   `read_regular_file`: no links, regular files only, at most 256 MiB (S3 objects too). Two
   instances of one connector type run with their own `stream`, so each keeps its own cursor.

Tables the protocol uses (Phase 1 migrations): `raw.manifest`, `stg.*`, `ops.cursor`, `ops.dead_letter`.

## Build order and status

Order from `docs/EXECUTION_PLAN.md`. Each connector is an independent task with fixture tests in
`tests/fixtures/<connector>/`.

| # | Connector | Reads | Status |
| --- | --- | --- | --- |
| 1 | `tabular` | CSV and Excel files | built, tested, live in demo (Gate 1) |
| 2 | `local_files` | Files on disk | built, tested, live in demo (Gate 1) |
| 3 | `s3` | S3 (SeaweedFS locally, AWS in staging) via boto3. Objects only; SQS events not built | built, tested, live in demo (Gate 1) |
| 4 | `documents` | PDF and DOCX through Docling; images (JPEG, PNG, TIFF, BMP, WEBP, GIF) through Docling OCR; plain text as-is | built, tested, live in demo (Gate 1) |
| 5 | `xes_ocel` | XES and OCEL event logs. Every event and trace attribute is kept, as text (ADR-13) | built, tested, live in demo (Gate 1) |
| 6 | `gleif` | GLEIF LEI extract (synthetic LEIs are tagged `assigned_for_teaching`) | built, tested, live in demo (Gate 1) |
| 7 | `postgres_cdc` | Fixture-based change feed. Logical replication is Phase 4 (watermark fallback first, ADR-10 gap 11) | built on fixtures, live in demo (Gate 1) |
| 8 | `mysql_mariadb` | Legacy MySQL/MariaDB source, read by watermark | built, tested, live in demo (Gate 1) |
| 9 | `erpnext` | ERPNext v16 through its REST API (fixture-based in the demo) | built, tested, live in demo (Gate 1) |
| 10 | `rest_api` | Generic REST with the SSRF guard (public addresses only, `is_global`; no proxy). Retries 429, 503 and other 5xx after Retry-After (capped at 60 s) or jittered backoff; 401 and 404 are dead-lettered at once. URLs in records are redacted. DONE means caught up: the next run starts again at the first page (ADR-13). Next links stay on the start origin, a repeated page stops the stream, at most 10,000 pages per run (ADR-14). Mock transport in the demo | built, tested, live in demo (Gate 1) |
| 11 | `sharepoint` | Microsoft Graph delta queries. Every page is fetched from the configured Graph host only (default `graph.microsoft.com`). A deletion (`@removed`) is a dead letter; stored versions are kept (ADR-13). Permission-only changes wait for a Phase 4 sweep (ADR-13 item 9). Mocked in tests and the demo | built, tested, live in demo (Gate 1) |

## Adding a connector

1. Write the fixture and a failing test first (TDD, CLAUDE.md rule 1).
2. Implement the protocol above. Keep the connector free of ontology logic: it emits envelopes only.
3. Add a row to the table with the test command that proves it.
4. Run `make test-py` and `make lint` before asking for review.
