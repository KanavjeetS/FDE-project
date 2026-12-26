# Runbook

Operating notes for the local stack, the projection probe, and what we measured. Phase 0 fills the
first two sections; later phases add to them.

## Local stack

Everything runs from the repo root through the Makefile. Secrets come only from `.env`, which
`make env` creates from `.env.example` and fills with random local-only values. Keys you supply
yourself (models, GitHub, AWS, SharePoint) stay blank until you provide them.

| Command | What it does |
| --- | --- |
| `make env` | Create `.env` (never overwrites values) |
| `make build-erp` | Build `ct-erpnext:v16.61.0` (ERPNext layered image plus `ct_hooks`) |
| `make up-core` | Postgres 17 + pgvector and SeaweedFS (bucket `ct-raw`) |
| `make up-erp` | core plus ERPNext on MariaDB 11.8 and Redis, with the `create-site` job |
| `make up-foundry` | core plus open-foundry (production mode), then `make foundry-init`, `make foundry-auth` and `make db-migrate` (see "open-foundry") |
| `make up` | all three profiles, then `make foundry-init` and `make db-migrate` |
| `make db-migrate` | apply `infra/postgres/migrations/*.sql` to core Postgres (idempotent; needs core up) |
| `make smoke` | stack smoke tests (needs the stack up) |
| `make stats` | one-off memory and CPU snapshot (`docker stats`) |
| `make down` | stop everything, keep volumes |
| `make reset-db CONFIRM=yes` | drop the core Postgres volume (`pg_data`) so `infra/postgres/init` runs again. It does not touch open-foundry's `foundry_pg_data` |

Migrations: `infra/postgres/migrations/NNNN_name.sql`, applied in name order, each idempotent
(`IF NOT EXISTS`). `infra/postgres/init` runs only on a fresh volume, so schema changes go in
migrations. Phase 0 has one migration: `0001_ont_property.sql`, the provenance catalog.

Ports on the host:

| Service | Port | Profile |
| --- | --- | --- |
| Postgres 17 (`controltower` database) | 5432 | core |
| SeaweedFS S3 | 8333 | core |
| ERPNext (site `erp.localhost`) | 8080 | erp |
| open-foundry API gateway | 4000 | foundry |
| Keycloak (OIDC, `/auth`) | 8180 | foundry |
| OpenFGA | 8280 | foundry |
| open-foundry's AGE Postgres | 5433 | foundry (finding F2: no clash with 5432) |

Compose validation (no stack needed, after `make env`):

```powershell
docker compose --env-file .env -f infra/docker-compose.yml --profile core --profile erp --profile foundry config --quiet
```

### Design notes

- Upstream services are reused with `extends` from the pinned submodules (`erpnext/frappe_docker`,
  `platform/open-foundry`). We add profiles, healthchecks and our env wiring; we do not fork their compose files.
- `OPENFGA_STORE_ID` is created by `make foundry-init`. Until then `.env` holds the placeholder
  `pending-foundry-init`, which keeps `config` valid and stops the api-gateway from starting.
- Two services have no healthcheck, for upstream reasons: OpenFGA (distroless image) and the OTel
  collector (distroless). Dependents wait with `service_started`.
- `ct_hooks` is layered on the ERPNext image from `erpnext/Containerfile`, not from `apps.json`,
  because it has no git remote yet. Once the repository is pushed, it can move into `apps.json`.
- Init SQL in `infra/postgres/init` runs once, on the first start of the volume.

## Gate 0 evidence

Run these in order after a clean `make env`. Paste the output into the PR description, not here.

| Check | Command | Pass when |
| --- | --- | --- |
| Stack up | `make up` | exits 0 with the "up:" line printed |
| Stack smoke | `make smoke` | all tests pass (schemas, extensions, ERPNext ping and login, open-foundry `__typename` with a token and a refusal without, `ct-raw` bucket, compose names documented, catalog) |
| Catalog | `uv run pytest -q tests/smoke/test_catalog_live.py` | 4 passed |
| Python | `make test-py` | all pass; coverage at least 85% |
| Infra | `uv run pytest -q tests/infra` | all pass |
| Lint | `make lint` | ruff, ruff format, mypy and ESLint clean |
| Hooks | `pre-commit run --all-files` | all hooks pass (ruff, mypy, eslint, gitleaks) |
| Idempotence | `make env` twice; `make db-migrate` twice | second run changes nothing |

CI runs `core` and `erp` only (ADR-9). The `foundry` profile is verified locally by `make up` and
`make smoke`.

Status, 2026-12-08, local stack with every profile up: `make smoke` 16 passed; catalog 4 passed;
`tests/infra` 16 passed; `pre-commit run --all-files` all hooks passed; a second `make env` left
`.env` unchanged; a second `make db-migrate` changed nothing. The catalog count above was 3 and
is 4 now. CI for the Phase 1 head runs on the `integration` workflow.

## Projection probe (task 0.13)

Status: run once on 2026-12-03 against the local stack. The probe exited 0, created 0 POs, and
the scratch site `probe.localhost` was dropped. The probe code is throwaway (`loader/probe/probe_50.py`);
it is not committed to `ct_hooks`.

How it was run: the probe was copied into `ct_hooks` in `ct-backend-1`, the first 50 MB of the XES
(enough for 50 traces) was copied to `/tmp` in that container, and the site was created through the
create-site job's environment so no DB password appears in a command. Then
`bench --site probe.localhost execute ct_hooks.probe_50.run`, then `bench drop-site probe.localhost --force`.

Findings, in order of how they stop the run:

| # | Step | Error | What it means |
| --- | --- | --- | --- |
| 1 | Company and fiscal years | `Could not find Warehouse Type: Transit` | A fresh v16 site has no `Transit` warehouse type, so Company creation fails. Fiscal years are not reached. |
| 2 | Supplier, for all 50 POs | `Could not find Supplier Group: All Supplier Groups` | The default supplier group name is not seeded on a fresh v16 site. Each PO stops here. |
| 3 | Not reached | Item, PO and submit validation | Each PO stops at step 2, so the item, UOM, and submit checks have not run. Expect more errors once 1 and 2 are fixed. |

XES shape, first 50 traces and 1,776 events:

- Trace attributes (16, present on all 50): Spend area text, Company, Document Type, Sub spend area
  text, Purchasing Document, Purch. Doc. Category name, Vendor, Item Type, Item Category, Spend
  classification text, Source, Name, GR-Based Inv. Verif., Item, concept:name, Goods Receipt.
- Event attributes (5, present on all 1,776 events): User, org:resource, concept:name, Cumulative net
  worth (EUR), time:timestamp.
- The XES events have no `Item` and no `Quantity`. The probe reads item codes from event attributes, so
  its item mapping is wrong for this file. In the real loader the item code comes from the trace
  attribute `Item`, and quantity and unit price come from the synthetic layer (DESIGN section 1),
  not from the XES. Fix this in Phase 1.

Consequence for Phase 1 and 3: the company and supplier-group setup must be seeded explicitly for v16
before any PO is created. The probe has done its job, so it is deleted or folded into Phase 3 as the
loader's setup step.

## Peak memory (task 0.14)

Status: a single snapshot, not a peak. Taken with `make stats` (`docker stats --no-stream`) right after
the probe, with the full stack up (all profiles). Total memory across the 24 containers is about
2.8 GiB (2,873 MiB). Largest consumers:

| Container | Memory | Likely role |
| --- | --- | --- |
| ct-debezium-1 | 652 MiB | open-foundry CDC |
| ct-keycloak-1 | 623 MiB | OIDC |
| ct-redpanda-1 | 326 MiB | open-foundry event bus |
| ct-db-1 | 299 MiB | ERPNext MariaDB |
| ct-backend-1 | 187 MiB | ERPNext backend |
| ct-otel-collector-1 | 123 MiB | telemetry |

A true peak needs sampling during the probe or a load test, not one reading after the work. That
sampling is still open. The container limit shown by `docker stats` (11.68 GiB) is the Docker VM
memory, not a per-container cap.

## Data plane: Gate 1 demo (task 1.8)

Needs `make up-core` (Postgres and SeaweedFS). Settings come from `.env`; S3 keys are never printed.

- `make ingest-demo` runs three checks and exits non-zero on failure. The first pass uses saved cursors
  in `ops.cursor`. The second pass reads every fixture again and must add 0 rows. The changed copy
  of `tabular/orders.csv` must add exactly 1 version.
- `make dq-report` writes `build/dq-report.html`: version counts by source, exact duplicate groups,
  near-duplicate links, dates before 2018 and after the load day (`ts_quality = pre_2018` or `future`), tied timestamps (events that share a
  time within one XES case or on one OCEL object; flagged, never reordered), and dead letters. Value
  mismatches are listed as not checked until Phase 3.
- `make test-py` and `make lint` run offline. Coverage must stay at or above 85%.

Things to know:

- The S3 sample objects are uploaded under `demo/` in the bucket only when missing. Later runs
  upload nothing.
- The first `make ingest-demo` downloads the Docling models from the Hugging Face Hub, unauthenticated
  unless `HF_TOKEN` is set. Images need Docling's OCR, so the OCR models download on first use too.
  Later runs use the local cache.
- Each `make ingest-demo` adds one stamped version of `orders.csv`, because the changed-copy check
  keeps its versions by design. A dev database therefore grows by one version per run.
- The XES fixture `tests/fixtures/xes_ocel/sample.xes` plants one tie: case `PO-1001` has two events
  at `2026-11-09T14:30:00.000+00:00` (Receive Goods, Confirm Receipt). The DQ report flags it.
  Changing the fixture adds one version on the next ingest.
- The Postgres volume is re-initialised only with `make reset-db CONFIRM=yes`, which deletes its data.
- `s3` and `documents` use an ACL configured per connector. Object ACLs on the source are not read,
  so the configured ACL must match the source's permissions.
- Links are never followed. A symbolic link in a file connector's folder, or a linked folder, is
  dead-lettered as "symbolic link refused". Nothing behind the link is read.
- `sharepoint` fetches only from its Graph host (`graph.microsoft.com` by default; the demo uses
  `graph.partner.test`). A saved cursor on another host is refused on every run, and each run then
  dead-letters it. The fix is to reset that connector's row in `ops.cursor`, not to widen the host.
- A `rest_api` or `sharepoint` URL in a record or dead letter has its token-like query values
  replaced by REDACTED. The saved cursor still holds the full next-page URL, so paging can resume.

## Data plane: database roles and access (ADR-11, ADR-12)

- Two NOLOGIN roles from migration `0003_security.sql`, narrowed by `0004_review_fixes.sql`
  (ADR-14). `ct_ingest` writes versions, permissions and audit rows only by calling
  `raw.accept_version`, which runs as its owner; it has no direct insert, update or delete on
  `raw` or `stg`. It saves cursors and dead letters in `ops` directly. `ct_reader` reads only the rows
  its principals can see and has no access to `ops` or `raw.acl_audit`. The service account switches
  with `SET ROLE`. The demo does this with `SET ROLE ct_ingest`.
- **The application logs in as `ct_app`** (ADR-15), not as the owner. It is not a superuser and is a
  member of `ct_ingest` only, so `RESET ROLE` gives back nothing more. `raw.accept_version` is owned
  by `ct_writer`, a no-login role, so it does not run as a superuser either. The owner login
  (`PG_USER`) is for migrations, `make dq-report` and the row-security tests only.
- **The `ct_app` password** is `PG_APP_PASSWORD` in `.env`: `make env` fills it with a random value
  when it is empty, and `make db-migrate` applies it. To rotate it: clear the value in `.env`, run
  `make env`, then `make db-migrate`. If `make db-migrate` stops with "PG_APP_PASSWORD is empty",
  run `make env` first.
- A reader sets its principals for the current transaction only:
  `SELECT set_config('ct.principals', 'group:east,group:finance', true)`. Unset or empty means it sees
  nothing (deny by default).
- Row-level security is enabled but not forced, so the table owner bypasses it. Every read and write
  must run after `SET ROLE ct_ingest` or `SET ROLE ct_reader`. The policies apply to the role in
  effect, whichever account logged in, so the application must always switch role. The live tests
  check this under `SET ROLE`. `make dq-report` runs as the owner and reads all rows by design, so it
  is not a reader.
- Permissions are per location (ADR-12). `raw.location_acl` is authoritative; `raw.manifest_acl` is
  a snapshot of what each version was ingested under. A revocation applies to every version of the
  location once the source reports it. The latency is up to the next ingest of that location; the
  15-minute target needs the schedules in Phase 4.
- An envelope older than the location's current permission time keeps its content but does not change
  the permissions. A replay cannot grant back a revoked principal.
- Every grant and revocation is written to `raw.acl_audit`.
- `make db-migrate` is idempotent. Run it twice and the second run changes nothing. It re-runs every
  migration file in order inside one transaction (ADR-14): a later file amends an earlier one, so it
  either applies completely or not at all.

## Data plane: back-dated rows, deletions and resets (ADR-13)

- **Back-dated data is not read by a normal run.** A file or row whose timestamp is behind a
  connector's saved cursor is skipped. This matters after a bulk copy that keeps old modification
  times (`cp -p`, unzip). To pick it up: reset that connector's row in `ops.cursor`, then rerun. The
  sink skips content already stored, so only new content is added. Check the run's counts after it.
- **A SharePoint deletion is a dead letter**, "removed at source; stored versions are kept". It is
  not an error to fix. Stored versions stay; deletions never remove history.
- **REST `DONE` means caught up.** The next run reads the API from the first page again, so new items
  are picked up and unchanged items are duplicates.
- **`ts_quality` flags:** `pre_2018` (before 2018-01-01) and `future` (after the load day). Values are
  kept as written and are flagged, never corrected.
- **A file with a modification time in the future moves its connector's cursor ahead** (ADR-14,
  deferred item). Files changed later, but with an earlier time, are then skipped. If the DQ report
  flags a `future` date on a file, reset that connector's `ops.cursor` row after fixing the clock.
  The permissions are not affected: their time is never later than now.
- **A file that changes back** (A, then B, then A again) keeps three versions. Rereading unchanged
  files after a cursor reset adds none: same content, source version and time is a replay.
- **Dead letters carry the cursor position** (`ops.dead_letter.cursor_position`), redacted like the
  error text. Use it to see where a stream stopped.
- **REST paging limits (ADR-14):** a next link must stay on the start URL's scheme, host and port,
  a repeated page stops the stream, and one run reads at most 10,000 pages, then resumes from the
  next page on the following run. A stopped stream shows as a dead letter.
- **Files are read without following links**, only if they are regular files, and only up to 256 MiB
  (the same cap for S3 objects). A refused file is a dead letter.
- **Two connectors of one type** (two folders for `tabular`, say) need their own `stream` in
  `run_incremental`, or they share one cursor. `run_pass` refuses two of one type.
- **Embedding near-duplicates are not built.** Linking uses MinHash with the numbers-and-dates guard
  only. The embedding model `BAAI/bge-small-en-v1.5` is approved (ADR-13, item 8). It is not wired yet, and
no embedding threshold is set until it is calibrated (D3).

## open-foundry

Production mode only (OPEN_FOUNDRY.md "Run modes"); decisions in ADR-16, HTTP contracts in
`docs/API.md`. Images are built locally from the pinned fork commit `v0.4.1-ct.3`.

| Command | What it does |
| --- | --- |
| `make up-foundry` | Starts the `core` and `foundry` profiles (including `mock-actions` on `127.0.0.1:8099`), runs `make foundry-init` (OpenFGA store id into `.env`), recreates `api-gateway` and `security-service` so they read the store id, waits for health, then runs `make foundry-auth` and `make db-migrate` |
| `make foundry-auth` | Idempotent. Keycloak realm roles, the `ct-*` test users (passwords from `.env`), the `ct-bridge` client and its mappers; disables the upstream `admin-test` and `dr-test` users; writes the user→organisation OpenFGA tuples; creates the read-only login `ct_reconcile` with `SELECT` on the pack tables only; then checks the result. Needs `api-gateway` to have pushed the `p2p` model, so run it after the stack is healthy |
| `make bridge` | Loads `ont` into open-foundry through `POST /api/v1/bulk/upsert` (objects, then links), converges the organisation→object tuples, then reconciles. Prints counts and timings only. Extra flags through `BRIDGE_ARGS`, for example `make bridge BRIDGE_ARGS="--ont-wins"` |
| `make bridge-check` | Reconciliation only (`--check`): compares `ont` with open-foundry and OpenFGA; no token, no write |
| `make foundry-reset CONFIRM=yes` | **Deletes data.** Empties open-foundry's records and history, audit log, consent, lineage and permission tuples (`infra/scripts/foundry_reset.sql`), then runs `make foundry-auth`. Keeps Keycloak, the schema registry, the OpenFGA store and models. Reload with `make bridge` |
| `make gate2` | The Gate 2 suite on the live stack. Its first test needs the empty tenant that `foundry-reset` leaves; it changes and restores fixture records |

`make bridge` flags: `--check`, `--no-reconcile`, `--ont-wins` (send rows held back by the
write-back rule, ADR-16 item 5), `--batch-size N` (1–1,000, default 1,000 or `BRIDGE_BATCH_SIZE`),
`--show-keys` (keys of refused operations; never Employee or Email). A re-run on unchanged `ont`
reports every object and link `unchanged` and writes no tuple.

**Bridge exit codes** (`dataplane/src/ct_dataplane/bridge/run.py`):

| Code | Meaning | What to do |
| --- | --- | --- |
| 0 | Done; reconciliation clean (or skipped) | — |
| 1 | Reconciliation not clean | Read the per-type lines: `missing`, `orphaned` (deleted in `ont`; not bridged until patch 4b), `hash_mismatch`, `value_drift`, link and tuple gaps |
| 2 | Usage or configuration | A variable is not set (the message names it; see `.env.example`), the bulk route is not mounted (`BULK_UPSERT_*` unset in `api-gateway`), a database login failed (`make db-migrate` for `ct_app`, `make foundry-auth` for `ct_reconcile`) |
| 3 | A batch or tuple write refused, or retries exhausted | The refused batch wrote nothing. Rerun with `--show-keys`; a `409 CARDINALITY_VIOLATION` is a many-to-one link moved to a new target (ADR-16 known limits) |
| 4 | `ont` integrity | A stored hash does not match, a key is malformed, or a required property is NULL. Fix the `ont` load, not open-foundry |
| 5 | Authentication | Token refused: check `CT_BRIDGE_CLIENT_ID` and the secret (`make foundry-auth`), or a 403 from the route: `BULK_UPSERT_CLIENT_IDS`, `BULK_UPSERT_TENANTS`, the `bridge` role |

`held_back > 0` prints a warning and the first 20 held keys (Invoice and PurchaseOrder only) and
does not change the exit code. `pending_write_back` rows (an action's value not yet in `ont`) are
clean by definition until Phase 5.

**Keycloak admin password does not match `.env`.** `make foundry-auth` fails to get an admin token
(HTTP 401). Keycloak reads `KEYCLOAK_ADMIN_PASSWORD` only when it first creates the `master` admin,
on a fresh `foundry_pg_data` volume, so a later value in `.env` is ignored. Fix (deletes data: ask
the owner first, rule 10): in one transaction on open-foundry's Postgres, check that the `master`
realm has exactly one user (`admin`), copy that user's rows (`user_entity`, `credential`,
`user_role_mapping`, `user_attribute`, `user_required_action`, `user_group_membership`) into schema
`spike_backup`, delete them, then restart `keycloak`; it recreates the admin from `.env`. Never touch
the `openfoundry` realm, and never print or pass the password on a command line. The backup holds a
credential row: drop it once the owner approves. The same rule applies to the `openfoundry` Postgres
role (`POSTGRES_PASSWORD` is read only on a fresh volume): align it with `ALTER ROLE ... PASSWORD`
through the container's local socket, reading the value from `.env` without echoing it.

**Rebuilding the images.** Docker Desktop can fail while unpacking layers when compose builds the
open-foundry services in parallel. Build them one at a time, with `GIT_REVISION` set to the fork
commit, then recreate:

```bash
export GIT_REVISION=$(git -C platform/open-foundry rev-parse --short=12 HEAD)
C="docker compose --env-file .env -f infra/docker-compose.yml --profile core --profile foundry"
for s in cel-evaluator security-service sync-engine ontology-engine action-executor api-gateway; do
  $C build "$s" || break
done
$C up -d
```

**Gate 2** runs from `tests/gate2/test_openfoundry_gate2.py` against `:4000` with real Keycloak
tokens. Run: `make foundry-reset CONFIRM=yes && make gate2`.

Evidence, 13 Dec 2026 (local laptop, fork `v0.4.1-ct.2`): **56 of 56 passed** in 25 s on an empty
tenant, including the load of 10,301 objects and 17,288 links within the 60 s limit, a second load
that changed nothing, and a clean reconciliation.

## Phase 3: data rebuild, projection and Gate 3 (task 3.24)

Measured values and procedure for Phase 3. Laptop with 12 GB RAM, WSL (Ubuntu-24.04), Docker with its
data on D:. A figure marked "projected" was not run end to end; every other figure was measured.

### Full data rebuild

Run in this order from the repo root:

1. `make land stage sim build-ont synth plant sample` (the data pipeline). `synth` took 692 s on the
   251,734-item BPI set.
2. Fixture removal, then the bridge (see "Fixture removal" and "Bridge" below).
3. `make project` (the projection into ERPNext).

### ERPNext image without a full build

A full `make build-erp` froze WSL on this 12 GB machine. Instead, layer the current `erpnext/ct_hooks`
onto the existing `ct-erpnext:v16.61.0` image with this two-line Dockerfile:

```dockerfile
FROM ct-erpnext:v16.61.0
COPY --chown=frappe:0 ct_hooks/ /home/frappe/frappe-bench/apps/ct_hooks/ct_hooks/
```

Build it as a layer on the existing image (`docker build -t ct-erpnext:v16.61.0 -f <that Dockerfile> erpnext/ct_hooks`), then run `make up-erp`. If a full build is ever needed, use
few parallel jobs and watch memory.

### Sample and projection

- `python -m ct_loader.sample --size 500` gives 500 POs and 1,524 items. All 204 forced planted POs
  are inside. This is the D13 fallback (ADR-18).
- Measured, 500-PO sample: 4,216 documents (500 POs, 1,406 receipts, 1,308 invoices, 1,002 payments)
  in 1,800 s, 2.34 docs/s, 0 errors. The first 500 documents ran at 1.66 docs/s.
- Projected, 1,500 POs: about 0.3 new documents/s, about 5.7 s per Purchase Invoice on large
  multi-line orders, 13,453 documents, about 12 h at that rate. This is under the 1 document/s stop rule.
- Profile: the time goes to ERPNext validation, mapping and submit. No missing index was found.

Projection rules found live:

- In ERPNext v16, Purchase Invoice Item links to its PO row by `po_detail`; Purchase Receipt Item links
  by `purchase_order_item`.
- ERPNext's mapping drops a PO row that is already fully billed or received. BPI bills and receives the
  same row more than once, so the projection rebuilds the row from the PO item (commit 047656e).

### Site create, drop and snapshots

| Step | Measured | Note |
| --- | --- | --- |
| Site create (`new_site.sh` with erpnext and ct_hooks) | several minutes | slow on this machine |
| `bench drop-site` of a loaded site | about 4 min | MariaDB `DROP DATABASE` |
| Masters stage | 854 masters in 36 s | |
| Snapshot `clean-base` | under 10 s | |
| Snapshot `golden` | under 3 min | |

### Fixture removal

`CONFIRM=yes make remove-fixture` needs the open-foundry `postgresql` compose service running, because
the backup includes a pg_dump. The measured run removed 1,000 POs, 2,000 receipts, 2,000 invoices,
1,200 payments, 3,300 items and 5,000 external ids. The backup goes to `data/work/backups/fixture-<time>/`
with a `SHA256SUMS` file.

Keep only the newest `fixture-*` directory for each real run. Older ones from failed attempts hold CSVs
only.

### Bridge

Stop ERPNext first (RAM), then `make up-foundry`.

| Run | Command | Measured |
| --- | --- | --- |
| First (needed once) | `make bridge BRIDGE_ARGS="--allow-mass-delete"` | 42 s; 10,301 objects soft-deleted (the fixture); reconcile clean |
| Second | `make bridge` | 0 changes, 15 s (budget 60 s) |

On the first run, one delete batch hit open-foundry's `CASCADE_LIMIT_EXCEEDED` at 10,000 links and was
split in two. The bridge now splits such batches automatically.

Soft-deleted rows stay in open-foundry's tables, flagged `_deleted_at`. Gate 3 counts live rows only.
Exit codes are listed in the open-foundry section above.

### reset-learner

`make reset-learner SITE=learner1.localhost` creates the site and restores it from the latest golden
snapshot, rotating keys. Measured: 329 s (limit 10 min).

The golden snapshot has no `encryption_key` in `site_config` until an encrypted value is stored, so
`fingerprint` reports `none` until then.

### Gate 3

`CT_GATE3_RESET=1 make gate3` gives 50 passed in about 4.6 min. Without `CT_GATE3_RESET` the reset test
is skipped.

### Cautions

- Never copy a site's `*site_config_backup.json` into `data/work/backups`. It holds the DB password, and
  G3.13 fails on it.
- Disk: D: had 29 GB free before the 500 load. Stop when free space falls below 15 GB.

### Phase 3 close-out

Verified:

- Gate 3: `CT_GATE3_RESET=1 make gate3`, 50 passed.
- Measured: second bridge run with 0 changes (15 s); reset-learner in 329 s; 500-PO sample load with
  0 errors.

Deliberately different from the plan:

- The sample is 500 POs (ADR-18, D13 fallback). The 1,500-PO figures in this section are projections,
  not runs.

Known follow-ups:

- `packs/p2p/provenance.yaml` now lists `process_event.price_before_eur` and
  `process_event.price_after_eur`, which `packs/p2p/schema/process-event.odl` does not declare.
- The 1,500-PO load needs roughly half a day of machine time.

## Phase 4: logic (task 4.23)

Measured values and procedure for Phase 4, on the full dev data (251,734 items). Every figure is
measured unless marked "computed" (arithmetic on measured values) or "inferred". The decisions and
their reasons are in ADR-19 in `DECISIONS.md`.

### Commands

Run from the repo root. The Make targets are in the `Makefile` (logic section).

| Step | Command | Note |
| --- | --- | --- |
| One run at the clock | `make logic` | exports to `data/work/logic/` |
| Clock | `make logic-clock CMD="show"` (or `"set end"`, `"advance 7d"`, `"freeze"`, `"step 7d"`) | `ops.clock` |
| Replay over time | `make logic-replay FROM=2018-02-15T00:00:00Z TO=end STEP=30d` | |
| Report | `make logic-report` | `data/work/logic/report-<as_of>.json` (fires per 1,000 items, inbox per analyst) |
| Lead-time model | `make leadtime` | ships only if it beats the baseline; output in `data/work/models/` |
| Gate 4 | `make gate4` | needs the Gate 3 planting on the dev database. Then score by hand in the trainer repo (`score.py` on `gate4-a.jsonl` and `gate4-noer.jsonl`) |

`make gate4` runs four exports: `gate4-noer.jsonl` (entity resolution off), `gate4-a.jsonl`,
`gate4-b.jsonl` and `gate4-ref.jsonl` (reference engine), then `pytest -q tests/gate4`.

### Full end-of-data tick

| Run | Time | Basis |
| --- | --- | --- |
| First run | 891 s (14 m 51 s) | measured |
| Later runs | 751 s, 677 s, 642 s | measured |

Budget: under 10 minutes. Stop rule: over 20 minutes. The tick is over budget and under the stop rule.
The likely cost is the per-candidate Python decide loop over about 330,000 candidates (inferred; not
profiled). Decision: accept for now, and optimize only if needed (ADR-19).

Not recorded in this section: the `item_facts` rebuild time, the R3 pairs time and the Python RSS
(plan section 10 budgets). They must be added from the run record before the phase is closed.

### Results on the full data

Fires per rule (first full run; per 1,000 items is computed from the counts):

| Rule | Fires | Per 1,000 items (computed) |
| --- | --- | --- |
| R1 | 7,052 | 28.0 |
| R2 | 988 | 3.9 |
| R3 | 7 | 0.03 |
| R4 | 3,384 | 13.4 |
| R5 | 13,044 (13,041 SPLIT) | 51.8 |
| R6 | 4 | 0.02 |
| R7 | 205,458 | 816 |
| R8 | 95,703 | 380 |
| DQ1 | 19,655 (19,572 opened; 83 adopted from the loader) | 78.1 |

- Declare checks (feature only): D2 = 659, D7 = 246, D6 = 2, others 0.
- Supplier risk: 2,025 suppliers scored.
- R7 and R8 volumes are driven by unplanted BPI data. They are reported, not tuned (ADR-19 L32).
- Determinism: two runs and the reference-engine run export byte-identical files. The repeat run
  opened, updated, resolved and reopened 0 exceptions in every rule.

### Tests

- `tests/gate4`: 70 passed.
- Unit tests: 1,906 passed, coverage 85.09 % (floor 85).

### Planted recall and false positives

Counts from the trainer scorer only; the key is not in this repo.

- Entity resolution on: 30 of 30 planted cases hit (R1–R8, DQ and X all 3 of 3).
- Entity resolution off: 29 of 30. The one miss is P-X-1, the expected entity-resolution miss.
- Controls: 1 false positive of 20 (C-R5-1). It is listed in the trainer's `MISS_LOG.md`. Its cause
  (unplanted real-data R5 SPLIT volume) is inferred from the reason mix, not confirmed per case.

### Lead-time model

Measured: shipped = true. Pinball loss at P50 is 3.0480 against a baseline of 3.1192; at P90 it is
2.1315 against 2.2804 (both beat the baseline). 6,603 predictions were written. Training took 34 s
(budget 5 min).

### Inbox volume

Open PO groups per analyst at the end are not recorded in this section. Read them from
`data/work/logic/report-<as_of>.json`. The target is under 200 per analyst (G4.10).

### Found live

- 4,159 items have no material type. R2 crashed on them. The fix is that a NULL item type is not a
  service (ADR-19 L24), as the spec's coalesce requires.

### Phase 4 close-out

Verified (measured): Gate 4 suite 70 passed; unit tests 1,906 passed at 85.09 % coverage; planted
recall 30 of 30 with entity resolution on; the determinism runs match.

Deliberately different from the plan:

- The ADR is numbered ADR-19, not ADR-18 as the plan says (ADR-18 is the Phase 3 sample-size entry).
- The tolerance is €1.00 absolute (owner decision O1). The ontology document says ±1 (ADR-17 item 1).

Known follow-ups (also in ADR-19 item 9):

- The full tick is over the 10-minute budget.
- The R7 (205,458) and R8 (95,703) volumes are large; they are unplanted-data driven.
- The root cause of C-R5-1 is not confirmed per case.
- Plan section 9.1 says MAE; section 3.13 and the code use pinball loss (pinball is used).
- The `gate4` target needs a check of the `tests/smoke/logic` fixture path.
- Open PO groups per analyst and the other §10 budget figures are to be recorded (see above).

## Phase 5: actions

Measured values and procedure for Phase 5 (actions and ERPNext write-back, Gate 5 on
learner1.localhost, 19 Dec 2026). Every figure is measured unless marked "inferred". The decisions
and deviations are in ADR-20 in `DECISIONS.md`; the plan and its "As built" section are in
`docs/phases/PHASE_5_PLAN.md`.

### Commands

Run from the repo root. The Make targets are in the `Makefile`.

| Step | Command | Note |
| --- | --- | --- |
| Gate 5 | `make gate5` | 22 passed in 99 s on learner1.localhost |
| Gate 5 from golden | `CT_GATE5_RESET=1 make gate5` | restores learner1 from the golden snapshot first; about 5 minutes extra |
| Gate 5 setup | `make gate5-setup` | Gate 5 setup; the plan's A6 covers the service user and test persons (ADR-20 item 1) |
| Action API | `make actions-api` | HTTP ingress on the host; no compose service yet |
| Action worker | `make actions-worker` | outbox worker on the host; no compose service yet |
| Anchor | `uv run python -m ct_actions.anchor` | writes the hash-chain head to the bucket on demand (the plan's A10 also calls for an hourly run) |
| ERPNext image | rebuild the two-line Dockerfile layer as in "ERPNext image without a full build" (Phase 3 section) | never a full `make build-erp` |
| ERPNext up | `make up-erp` | after the image rebuild |
| Learner cache | `bench --site learner1.localhost clear-cache` (inside the ERPNext backend container) | required after a rebuild, or the new `ct_hooks` do not load |

Order after an ERPNext image rebuild: rebuild the layer, `make up-erp`, clear the learner site
cache, then `make gate5`.

The API and the worker should not run with `PG_PASSWORD` (the superuser) in their environment.
Only seeding needs it. This is still open (ADR-20).

### Gate 5 results

| Check | Result | Basis |
| --- | --- | --- |
| `make gate5` | 22 passed in 99 s | measured (independent rerun by the lead) |
| Unit, actions with tests/gate4 | 730 passed, 25 skipped; with `CT_ACTIONS_SCRATCH=1`, 685 actions tests passed | measured |
| Unit, ct_hooks | 522 passed | measured |
| ruff and mypy | clean (140 files) | measured |
| Guard bypass routes | 17 probed live; all refused 403 with a fixed message; nothing changed | measured |
| Coverage of `ct_actions` (G5.10) | not measured as a figure (config check only) | not measured |

Per check (ADR-20 lists the detail):

- G5.1 hold, release and undo round trip on one invoice; no release date set.
- G5.2 lost create after a forced timeout: lookup confirmed one PO and one email. The email was
  counted with the db-level `ct_hooks.api.find_communication`, because the service user cannot
  list Email communications.
- G5.3 audit rows and hash chain verify; UPDATE, DELETE and TRUNCATE refused.
- G5.4 cross-role attempt refused twice (service, then ERPNext guard, 403).
- G5.5 segregation of duties and value limits.
- G5.6 stale write ends FAILED STALE, nothing written.
- G5.7 all undos (raise PO to delete draft, approve to cancel, hold PO to resume, query to close).
- G5.8 anchor written; Object Lock unsupported, recorded as `lock_state = unsupported`.
- G5.9 boundaries: part of the 22 passed.

### Found live

- The guard first ran as `before_request`, which runs before authentication. The service user
  looked like Guest. It moved to `auth_hooks`, and enforcement was added per document, because a
  route allow-list alone is bypassable (ADR-20 item 2).
- The first anchor failed because `.env` sets `AWS_PROFILE=controltower`, which does not exist.
  The S3 client now pins the profile to `default` (ADR-20 item 8).
- The WSL host clock steps backwards by 1 to 2 s. This made a drain miss a just-queued row. The
  gate harness uses a monotonic clock; the production worker is unchanged (ADR-20 item 10).
- SeaweedFS does not support Object Lock (ADR-20 item 9).
- `hold_comment` stays on an invoice after release; ERPNext does not clear it (ADR-20 item 12).

### Phase 5 close-out

Verified (measured): Gate 5 22 passed in 99 s; the unit and lint results above.

Known follow-ups (also in ADR-20):

- The webhook mapping of supplier and material keys for RaisePurchaseOrder and
  OpenSupplierQuery is deferred and fails closed.
- `mock-actions` is still the compose target of `ACTIONS_URL`.
- Object Lock is unsupported.
- `raise_po` and `approve_po` check the limit on different values (net and grand total).
- The bridge check A13 was not run.
- learner1 has no fiscal year that covers today.
- ERPNext guard coverage of every `db_set` write was not audited.

## Phase 6: workbench (Gate 6)

Decisions and deviations: ADR-21. Contract: `webapi/API_CONTRACT.md`. Figures are measured unless
marked otherwise. Gate 6 is **partly run** (see "Gate 6 status").

### Commands

| Step | Command | Note |
| --- | --- | --- |
| BFF | `make webapi` | `python -m ct_webapi` on 127.0.0.1:`${WEBAPI_PORT:-8090}`; needs `WEBAPI_AUTH=dev` and `WEBAPI_SESSION_SECRET` (`make env` generates it) |
| Front end, dev | `make web-dev` | Vite on :5173; `/api` is proxied to the BFF |
| Front end, preview | `make web-preview` | `pnpm build`, then `vite preview` on :4173; `/api` proxied |
| Read API timing | `make gate6-perf` | G6.3 only; needs the BFF running |
| Gate 6 | `make gate6` | runs `scripts/gate6.sh`; evidence under `data/work/gate6/` |
| Gate 6 from golden | `CT_GATE6_RESET=1 make gate6` | restores learner1 from golden first (about 5 minutes extra) |

Safety notes:

- The BFF is read-only in Postgres (role `ct_web`) and writes nothing. Writes go through the action
  service, which writes to ERPNext (ADR-7). `make gate6` runs against **learner1.localhost**, and the
  hold and release it performs change that site only.
- `make gate6` starts its own action service on port **8098**, not 8099, because the `mock-actions`
  container publishes 8099. It sets `ACTIONS_URL` for the run only. It stops what it started.
- Development sign-in is for the local stack. The BFF binds to 127.0.0.1; never expose it.
- Do not run `make build-erp`, `reset-learner` or touch golden for Gate 6. If ERPNext code changes,
  follow "Phase 5: actions" (thin-layer rebuild, `make up-erp`, `clear-cache`).

### Gate 6 status

| Check | Status | Basis |
| --- | --- | --- |
| G6.1 browser e2e (sign in, triage, hold, release) | **pending** | Chromium cannot start: system libraries `libnspr4` and `libnss3` are not installed (exit code 127). Not run |
| G6.2 ERPNext and audit agree after G6.1 | **pending** | needs the record G6.1 writes (`e2e.json`) |
| G6.3 read API p95 | **pass**: p50 24.9 ms, p95 33.73 ms (bound 300 ms), 200 requests, 0 failures, 345,296 open exceptions | measured, `data/work/gate6/perf.json` |
| G6.4 browser p95 | **pending** | same cause as G6.1 |
| G6.5 axe-core accessibility | **pending** | same cause as G6.1 |
| G6.6 boundaries (`ct_web` refused writes, no ERP client or SQL write in `webapi/`, no token in bundle) | **pass** | measured (tests passed in the last gate log) |
| G6.7 lint, unit tests, coverage | see evidence | not recorded here |

To close the pending checks: `sudo apt-get install libnspr4 libnss3` (or `playwright install-deps`
from `web/`), then `make gate6`. Do not report Gate 6 as passed before that run is green.

## Phase 7: assistant (Gate 7)

Decisions and limits: ADR-22. Module interfaces: `assistant/INTERFACES.md`. Migration `0015`.

### Commands

| Step | Command | Note |
| --- | --- | --- |
| Offline evaluation | `make eval-offline` | replays recorded answers; no network, no secrets; costs nothing. The recordings in the repository are **fake** scripted answers, so a green result tests the harness, not the model |
| Live evaluation | `make eval` | needs `ANTHROPIC_API_KEY` or a Bedrock profile in `.env`; stops at `CT_EVAL_BUDGET_USD` (default 20). **NOT RUN: no credential was provided by the owner** |
| Gate 7 | `make gate7` | `ct_assistant` and `tests/gate7` tests, then `make eval`; without a credential the live part cannot pass |
| One exception | `make assistant-run EXC=<exception id>` | proposes an action; writes only the run store; needs a credential |

Safety notes:

- `make eval` and `make assistant-run` send case data to the model provider and cost money. Run them
  only with the owner's yes. `select_client` refuses before any call when no credential is set.
- The assistant never writes business data. A person approves, edits or rejects in
  `ct_assistant.review`; only approve or edit reaches the action service.
- Never open `trainer/answer_key*.json`. Only the trainer scorer reads it; the blind manifest is
  `data/work/eval/blind_cases.json` (gitignored).
- Outputs go to `data/work/eval/<run id>/` (`summary.json`, `outputs.jsonl`, `comparison.json`,
  `human_check.csv`).

### Gate 7 status

| Check | Status | Basis |
| --- | --- | --- |
| G7.1, G7.8, G7.9 offline tests | 22 passed | measured |
| G7.2 offline replay | harness green on `eval-replay-20261219T112120Z` (fake recordings) | measured, not a model result |
| G7.3 to G7.7 live evaluation | **NOT RUN** (no credential provided by owner) | not run |
| G7.10 approval path, live part | **NOT RUN** | not run |

## Phase 8: knowledge layer (Gate 8)

Decisions, gaps and the BM25 note: ADR-23. Module interfaces: `knowledge/INTERFACES.md`.
Migration `0016`. Needs the core stack up (Postgres with pgvector and SeaweedFS). Keycloak (foundry
profile) is needed only for the MCP server and the cross-user tests that use real tokens.

### Commands (in order)

| Step | Command | Note |
| --- | --- | --- |
| Model download | `make kl-models APPROVE_DOWNLOAD=yes` | downloads `BAAI/bge-small-en-v1.5` (about 65 MB) at the pinned revision into `KL_MODEL_DIR` (default `data/work/models/hf`). Refuses without `APPROVE_DOWNLOAD=yes` |
| Corpus | `make kl-corpus` | writes the seeded synthetic corpus to `data/raw/enterprise/` (4,000 documents, seed 7) |
| Ingest | `make kl-ingest` | lands through the Phase 1 connectors, then writes `kl.*`; idempotent (a rerun embeds 0 chunks) |
| MCP server | `make kl-mcp` | 127.0.0.1:`${KL_MCP_PORT:-8765}`; every call needs a Keycloak bearer token with audience `ct-kl` |
| Benchmark | `make bench` | writes `build/kl-bench/report.md` and `results.json` (rows B0 to B8, latency budget) |
| Gate 8 | `make gate8` | `pytest tests/gate8` on the live stack |

Safety notes:

- `kl-ingest` writes only `raw.*` and `kl.*`, never `ont`. It purges cache rows of a changed scope.
- A location the ACL sidecar (`acl.jsonl`) does not name is dead-lettered ("no ACL for this
  location in acl.jsonl") and purged from `kl` with its old ACL (fail closed). After
  `make kl-corpus` regenerates the corpus, `seed_s3` uploads the new `s3/` objects but does not
  delete the old ones, so the bucket keeps objects of the previous corpus: on 20 Dec 2026 that was
  1,345 `s3` dead letters per run. They are expected and harmless now; before the fix, `kl` kept
  those 1,345 locations under their old ACL, which the Gate 8 bench counted as a leak (1 of 91 in
  B3, B4, B8: Q54, ct-ap-clerk, an old `s3/finance/DOC-002291.md` that `group:finance` could read,
  whose id the new corpus gives to a legal-only contract). `tests/gate8/test_gate8_ingest.py`
  checks that every `kl` location carries exactly its sidecar ACL.
- The MCP server binds to localhost and refuses a request without a valid token (401, logged in
  `kl.query_log` as denied). Keep it on localhost.
- `KL_RERANK` is off by default; set `KL_RERANK=1` only after downloading the reranker.
  `KL_LLM=off` is the default; no model is called.
- The text-search stage is Postgres `ts_rank_cd`, not BM25 (ADR-23 item 3).

### Gate 8 status

| Item | Result | Basis |
| --- | --- | --- |
| Ingest on the generated corpus | 6,002 locations, 5,665 documents, 5,868 chunks (20 Dec 2026, after 1,345 stale-ACL locations were purged) | measured |
| Rerun of ingest | 0 chunks embedded | measured |
| XLSX table (`po_summary.xlsx`) | not ingested | measured gap |
| Rerank | off | by configuration |
| Benchmark B0 to B8 and latency budget | see evidence (`build/kl-bench/report.md` once `make bench` has run) | not recorded here |
| Cross-user attempts, router SQL, audit log, coverage | see evidence (`make gate8`) | not recorded here |

### Seeded on-hold data (dev only)

The dev ontology had no invoice on hold, so the on-hold questions could not test anything. The
owner approved seeding five holds on learner1 (20 Dec 2026). `make seed-on-hold` does it.

- Dry run (default, changes nothing): `make seed-on-hold`
- Hold them: `make seed-on-hold APPLY=yes`

The script (`scripts/seed_on_hold.py`) picks up to five submitted, outstanding, not-held purchase
invoices of learner1, each at most 10,000 EUR, one per supplier. It prefers suppliers that the
question file names, then takes the rest in supplier-code order. The exclusions are the Gate 5
target (`ACC-PINV-2026-00765`) and the Gate 6 target in `data/work/gate6/target.json`. Each hold is
requested as `hold_invoice` for `mia.manager` (AP_MANAGER) with the reason
"Dev seed: on-hold test data (owner-approved 20 Dec 2026)". The script runs the action service
pre-check, then the request, then the outbox worker, with the same learner1 transport as Gate 5. It
then checks ERPNext (`on_hold` = 1, the comment) and the `ont.action` row (EXECUTED) and its audit
record. Nothing writes ERPNext or the `ont` tables directly.

Re-running is idempotent: a supplier whose invoice a previous seed still holds is skipped. The
chosen invoices and their action ids are written to `data/work/seed_on_hold.json`.

Undo, through the action path only: for each recorded `action_id`, undo the hold. This is
`POST /actions/undo` on the action service (`make actions-api`, bearer `ACTIONS_TOKEN`) with body
`{"action_id": "<id>", "actor": "mia.manager"}`. The undo is a `release_invoice` that restores the
saved comment, which the Gate 5 suite checks the same way. A release of a seeded invoice needs no
second approver, since each is at most 10,000 EUR.

Holds reach `ont` (ADR-25). A hold executed through the action service sets `ont.invoice.on_hold`
and `hold_comment` (the action's reason) in the same transaction as the action state and audit; a
release clears `on_hold` and keeps the comment, as ERPNext does. A lock or other transient database
error rolls that settle back and the worker settles the row again on its next claim. Apply the
grant with `make db-migrate` (0017). For holds made before that, or to bring `ont` into
step with the action history, run the backfill:

- Dry run (default, writes nothing, prints counts): `make reconcile-holds`
- Write it: `make reconcile-holds APPLY=yes`
- Leave one ERPNext invoice as it is: `make reconcile-holds APPLY=yes EXCLUDE=ACC-PINV-2026-00098`

The backfill takes the latest EXECUTED `hold_invoice` or `release_invoice` per invoice, by the time
its settlement was audited. It runs as the owner login and prints counts only. Check with
`SELECT count(*) FILTER (WHERE on_hold) FROM ont.invoice;`. `kl.v_invoice` is scoped by the
`ct.principals` setting, not by row security: as the owner it returns 0 rows, so query `ont.invoice`
or set `ct.principals` to a role such as `role:analyst`.

Measured on the dev database (20 Dec 2026): 0 held before, 5 after, with ACC-PINV-2026-00098
excluded. Its latest executed action is a Gate 5 hold, but ERPNext reports it not held, so the
owner decides. Live check of the write-back (same day): ACC-PINV-2026-00130 held and then undone
through the action path; `ont.invoice` followed both (true with the reason as comment, then false
with the comment kept), and the audit payload recorded `ont_invoice_hold` `updated` each time. A
later dry run: 13 invoices with history, 11 in step, 0 to change, 2 where ERPNext disagrees
(ACC-PINV-2026-00018 and -00098).

Note: `make reconcile-holds` uses `ERPNEXT_SERVICE_API_KEY`/`_SECRET` from `.env`, and reaches
ERPNext at `ERPNEXT_URL`, or, when `ERPNEXT_EXEC_CONTAINER` and `ERPNEXT_EXEC_SITE` are both set,
inside that backend container with that site as Host (`ct_actions/exec_transport.py`). On this dev
stack the frontend proxy on `ERPNEXT_URL` serves only the default site (erp.localhost), so for
learner1 `.env` holds the learner1 service key in the service pair, `ERPNEXT_EXEC_CONTAINER=ct-backend-1`
and `ERPNEXT_EXEC_SITE=learner1.localhost` (set 21 Dec 2026). Without the exec pair the target would
ask erp.localhost and get 401. Dry run on 21 Dec 2026 through the container: 14 invoices with
history, 14 in step, 0 to change, 0 where ERPNext disagrees.

Known gap: a hold made directly in ERPNext by a person is not read back into `ont`. Follow-up: an
ERPNext-to-`ont` hold refresh in the loader. Until then, run the backfill after such a change.

## Phase 9: proof, deployment, course pack (Gate 9)

Decisions: ADR-24. **Owner decision: no deployment and no AWS spend.** Everything below that touches
AWS is Track B and was **NOT RUN**. Track A (local) targets spend nothing.

### Track A commands (local, no AWS)

| Step | Command | Note |
| --- | --- | --- |
| Terraform static checks | `make tf-check` | fmt, `init -backend=false`, `validate`, checkov. No AWS call |
| Terraform offline plan | `make tf-plan-offline` | dummy keys and `offline.tfvars`; writes `infra/terraform/envs/staging/offline.tfplan`. No AWS call |
| Local CI | `make ci-local` | runs the quality steps on a clean worktree at HEAD (refuses a dirty tree); writes `build/ci-local/<sha>.json` |
| Backup | `make backup-all` | checksummed set under `data/work/backups/`; needs the core and erp stacks up |
| Restore rehearsal | `make restore-rehearsal` | restores into compose project `ctrestore`; **stop the dev stack first** (RAM and ports); refuses project name `ct`; prints `elapsed_s` (target under 1800) |
| Learner sites | `make provision-learners N=5` | creates learner1..N from golden |
| Load test, reduced scale | `make loadtest SITES=5 USERS=30 DURATION=10m` | local Locust run via `uvx`; thresholds: p95 read under 2 s, p95 write under 5 s, errors under 1 %; verdict in `data/work/loadtest/verdict.json` |
| Hidden-set proof | `make proof-hidden` | works in a throwaway copy `ct_marking` (needs 15 GB free beyond its size); refuses `controltower`; prints counts only; do not change rules because of the result |
| Private repo check | `make check-private` | trainer repo is PRIVATE and no answer key is in the main history |
| Course pack | `make course-pack` | builds `build/starter/` and checks it |
| Gate summary | `make gate9` | runs `tests/gate9`, `tests/terraform`, `tests/deploy`, `tests/load` |

### Track B commands (AWS; NOT RUN, need the owner's yes)

| Step | Command | Note |
| --- | --- | --- |
| Real plan | `make tf-plan` | read-only against the account; needs `infra/terraform/envs/staging/staging.tfvars` and credentials |
| Apply | `make tf-apply APPROVE_SPEND=yes` | **creates billable AWS resources.** Refuses without `APPROVE_SPEND=yes` and without a saved plan. Never set `APPROVE_SPEND` on your own |
| Secrets | `bash infra/deploy/push_secrets.sh` | writes `/ct/staging/*` from `.env` through stdin |
| Deploy | `make deploy ENV=staging` | **only `ENV=staging` exists**; refuses without a green `ci-local` record for HEAD |
| Smoke | `make staging-smoke ENV=staging` | every host runs HEAD; no unhealthy container |
| Stop and start | `make deploy-stop` / `make deploy-start` | stopped instances cost only EBS |
| Teardown | `make deploy-destroy` | **prints** the steps in `infra/deploy/DESTROY.md`; destroys nothing |
| 30-site load test | `make provision-learners N=30 TARGET=staging P=4` then `make loadtest SITES=30 USERS=30 DURATION=15m TARGET=staging` | G9.8; cost applies while the cohort topology runs |

Safety notes:

- Terraform state is local and gitignored. Secrets are never in Terraform.
- `terraform destroy` fails on the artifacts bucket (`prevent_destroy`) and on the audit bucket
  while Object Lock retention runs. Use `infra/deploy/DESTROY.md`; do not remove the guards without
  the owner's yes.
- Check Billing the day after any apply or destroy.

### Gate 9 status

| Check | Status | Basis |
| --- | --- | --- |
| G9.1 hidden-set proof | see evidence (`docs/evidence/gate9/G9.1.json`) | not recorded here |
| G9.2 `tf-check`, G9.3 `tf-plan-offline` | built; results see evidence and `tests/terraform` | not recorded here |
| G9.4 `ci-local` | built; record in `build/ci-local/<sha>.json` | not recorded here |
| G9.5 staging deployed and smoke-tested | **NOT RUN** (owner chose not to deploy) | not run |
| G9.6 restore rehearsal | built; `elapsed_s` see evidence | not recorded here |
| G9.7 load test, 5 sites local (reduced scale) | built; verdict see evidence (`data/work/loadtest/verdict.json`) | not recorded here |
| G9.8 load test, 30 sites on AWS | **NOT RUN** | not run |
| G9.9 private trainer repo | see evidence (`make check-private`) | not recorded here |
| G9.10 course pack | built; `make course-pack` | not recorded here |

### Safe Gate 8 benchmark boundary

The Gate 8 tool seeds synthetic principals and clears generation-scoped answer caches. **Never run it against a customer database or the normal controltower database.** Provision a dedicated database named `ct_bench_<fixture>` on a local PostgreSQL server holding only synthetic benchmark data, plus a disposable local identity fixture. Set `PG_DB` and `BENCH_DISPOSABLE_DB` to that exact database name; pass the latter in the environment to `make bench`. Both actual SQL sessions verify the selected database and the server's loopback address before mutation. A Docker port mapping, proxy or SSH tunnel is **not** evidence of a disposable database: remote endpoints and any server reporting a non-loopback address are refused. Direct local-only identity requests do not use ambient proxies or follow redirects. No named database or localhost check replaces the operator's responsibility to isolate the fixture.

A completed invocation writes `build/kl-bench/{results.json,report.md,status.json}` and records the SHA-256 of question-file bytes and the observed PostgreSQL version. One invocation per checkout; use separate worktrees for parallel trials. The fresh acceptance check verifies both artifact hashes and refuses incomplete runs. The committed historical `docs/evidence/gate8/` report is never automatically replaced. Keep root data, schema, known questions and embedding model revisions independently pinned for a comparable rerun; matching the number of generated documents is not sufficient.

Generate a new invocation identity once per attempt, e.g. `export BENCH_RUN_ID="$(python -c 'import uuid; print(uuid.uuid4().hex)')"`, and keep that exact value for the matching acceptance command. A run is marked incomplete before connecting to a DB or validating its settings. Completion binds the clean Git commit/tree, generated corpus tree (including every regular file, questions and ACL) byte hashes, and a digest of non-secret options/validated local identity endpoints. The gate recomputes the binding; a receipt from another invocation, source revision, configuration or workload cannot pass it. Credentials are not included in the fingerprint. The binding does **not** independently attest model weights, the database snapshot, or that a local machine was never compromised; retain those separately before generalizing benchmark comparisons.
