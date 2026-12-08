# Phase 1 — Data plane: task list for approval

**Status: APPROVED on 3 Dec 2026 with D1–D5 as recommended. Built, as of 8 Dec 2026:** tasks 1.1–1.8 and 1.10 are done, and the Gate 1 checks pass (`make ingest-demo` twice, `make dq-report`, `make smoke`, `make test-py`, `make lint`). Task 1.9: the connector reviews and their triage fixes are done, and a full code review and security review ran on 8 Dec 2026 (Sonnet, after the Opus limit). They found no blocker; the important findings are fixed (ADR-14, migration 0004). The application now logs in as `ct_app`, not the superuser (ADR-15). Open: the source of the reader's principals and `defusedxml` (ADR-14 items B and C, owner), the embedding threshold (ADR-13 item 8, Phase 8) and the SharePoint permission sweep (ADR-13 item 9, Phase 4).
Written from BUILD_PLAN Phase 1, EXECUTION_PLAN
Phase 1, CONNECTORS.md (the Phase 0 contract) and DATASETS.md. Phase 1 starts only after the Gate 0 evidence
in `docs/RUNBOOK.md` is complete.

## Prerequisites

| Item | State on 3 Dec 2026 |
| --- | --- |
| Gate 0 passes (`make up && make test` on a clean clone, CI green) | **Open.** `main` integration failed twice; a fix is merged (PR #2) and its run is in progress. Node 24 is missing in WSL, so `make test` is not verified here |
| Phase 0 review (0.15, Opus `code-reviewer` and `security-reviewer`) | **Open.** Only an inline review has run |
| ADR-10 owner decisions, gaps 5–13 | **Open** (owner to confirm) |
| BPI 2019 XES and OCEL in `data/raw/` | Present (`bpi2019/`, `bpi2019_ocel/`, `gleif/`, `ocel_*`) |
| Remaining datasets in DATASETS.md | Not downloaded. Each download needs your approval (filename, source, size) |

## Findings that change the BUILD_PLAN wording

- **F1 — S3 is SeaweedFS, not MinIO** (ADR-8). EXECUTION_PLAN's Phase 1 order still says "s3 (MinIO)". This plan
  uses SeaweedFS on port 8333. The `s3` connector stays boto3 against `S3_ENDPOINT`.
- **F2 — Gate 1 has two wordings.** BUILD_PLAN: "re-running ingests 0 new rows". EXECUTION_PLAN adds "a changed
  file ingests exactly 1 new version". This plan tests both.
- **F3 — The 1948 dates are real dirt.** DESIGN "Known dirt to keep, not fix" lists event timestamps from 26 Jan
  1948 to 9 Apr 2020. Phase 1 flags them, never corrects them (`ts_quality`, DESIGN section 4).
- **F4 — Model routing.** EXECUTION_PLAN assigns Opus to specs and reviews, Haiku to connectors, Sonnet to
  wiring. Reviews by Opus need a separate Opus run; in this session the review is inline unless you ask otherwise.

## Decisions needed before Phase 1 starts

| # | Decision | Recommendation | Alternatives |
| --- | --- | --- | --- |
| D1 | Connector scope for Phase 1 | Build all 11 connectors with fixture tests. Run `sharepoint` against a mock (Graph delta) and `postgres_cdc` as watermark-only first (ADR-10 gap 11) | Ship fewer connectors and add the rest in Phase 8 |
| D2 | Which datasets to download now | Only what Gate 1 needs (see the DATASETS.md source placement). Confirm each file before download | Fixtures only, no real downloads, until Phase 3 |
| D3 | De-duplication thresholds | MinHash ≥ 0.85 and embedding ≥ 0.97, as EXECUTION_PLAN says, both as links only | Tune on the fixtures first, then fix the values in an ADR |
| D4 | Docling (documents connector) | Use Docling, pinned, with its models fetched once into a cache. Model downloads need your approval | A lighter PDF/DOCX parser, with a documented quality loss |
| D5 | Gate 1 scope | Both wordings from F2 | BUILD_PLAN only |

## Build order

Each connector is an independent task, built test-first to the `connector-authoring` contract and the rules in
`docs/CONNECTORS.md`. Order from EXECUTION_PLAN: tabular → local_files → s3 → documents → xes/ocel → gleif →
postgres_cdc → mysql_mariadb → erpnext → rest_api → sharepoint.

## Tasks

| # | Task | Output | Test first |
| --- | --- | --- | --- |
| 1.1 | `Envelope` (frozen dataclass), validation and sha256 helper | `dataplane/src/ct_dataplane/envelope.py` | Unit tests on every field, hash and ACL copy |
| 1.2 | Migrations: `raw.manifest`, `stg` base tables, `ops.cursor`, `ops.dead_letter` | `infra/postgres/migrations/0002_*.sql` onward, applied by `make db-migrate` | Live smoke test: tables exist and constraints hold |
| 1.3 | Connector protocol, cursor store, retry with jittered backoff, dead-letter writer | `dataplane/src/ct_dataplane/connector.py`, `cursor.py`, `retry.py` | Unit tests with a fake connector: resume from cursor, dead-letter after N retries |
| 1.4 | Seeded fixtures for every source type | `tests/fixtures/<connector>/` | Fixture checksums in a test, so a changed fixture fails |
| 1.5 | Connectors, one at a time, in the D1 order | `dataplane/src/ct_dataplane/connectors/<name>.py` | Fixture test per connector, plus one negative test (bad input, dead letter) |
| 1.6 | De-duplication: exact by sha256; near-duplicate links only; hard-negative guard | `dataplane/src/ct_dataplane/dedup.py` | Hard-negative test: chunks whose numbers or dates differ are never collapsed |
| 1.7 | DQ report (counts, linked duplicates, 1948 dates, tied timestamps, value mismatches) | `make dq-report` → HTML | Report test on a fixture with known defects |
| 1.8 | `make ingest-demo` wiring, then the Gate 1 checks | Makefile target | Runs the demo twice; second run must ingest 0 rows; a changed file must ingest exactly 1 new version |
| 1.9 | Reviews: `code-reviewer`; `security-reviewer` on SSRF (`rest_api`), secrets (`.env` only), ACL loss | Findings fixed before the gate | Blocker and important findings closed |
| 1.10 | Docs: CONNECTORS.md status table, RUNBOOK "Data plane" section | Docs updated | — |

## Gate 1

- `make ingest-demo` loads one sample of every source type into `stg`.
- `make dq-report` shows counts, linked duplicates, and the 1948 dates flagged.
- A second `make ingest-demo` run ingests 0 new rows.
- A changed fixture file ingests exactly 1 new version.
- `make test-py` and `make lint` pass, with coverage at least 85%.

## Out of scope for Phase 1

open-foundry patches and the `p2p` pack (Phase 2), the BPI loader and ERPNext projection (Phase 3), the knowledge
layer (Phase 8), and any AWS resource (Phase 9). Live SharePoint and live AWS SQS tests stay behind flags and do
not run in CI.

## Risks

| Risk | Mitigation |
| --- | --- |
| Gate 0 is not closed, so Phase 1 starts on an unverified base | Do not start 1.1 until Gate 0 passes |
| Docling and its models are large and slow | Pin, cache, and keep the connector test on fixtures only |
| Connectors that read ERPNext's MariaDB need credentials | Read-only role, supplied through `.env`; the test uses a fixture database |
| Parallel connector work collides on shared files | One writer per file; shared code changes go through 1.1–1.3 first |
