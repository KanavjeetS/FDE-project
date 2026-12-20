# Architecture decision records

ADR-1 to ADR-5 (ERPNext hosting, BPI load scope, rules engine, course weeks, licence) are
recorded in `docs/DESIGN.md` §13 and are not repeated here. Every new or changed decision
gets an entry below. An accepted ADR is changed only by a new ADR that supersedes it.

| ADR | Title | Status | Date |
| --- | --- | --- | --- |
| ADR-0 | Development environment: WSL2 Ubuntu 24.04 | Accepted | 2 Dec 2026 |
| ADR-6 | Postgres `ont` is the system of record; open-foundry holds the operational slice | Accepted | 2 Dec 2026 |
| ADR-7 | One write path: open-foundry triggers `actions/`, which alone writes to ERPNext | Accepted | 2 Dec 2026 |
| ADR-8 | Local object storage: SeaweedFS replaces MinIO | Accepted | 2 Dec 2026 |
| ADR-9 | CI runs integration on the standard GitHub runner | Accepted | 2 Dec 2026 |
| ADR-10 | Resolutions of the prompt-versus-docs gaps for the data-sources layer | Gaps 1–4 accepted; 5–13 decided (table below) | 3 Dec 2026 |
| ADR-11 | Row-level security and database roles for the data plane | Accepted | 8 Dec 2026 |
| ADR-12 | Access is per location: a revoked permission reaches every version | Accepted | 8 Dec 2026 |
| ADR-13 | Triage decisions: back-dated rows, deletions, REST and XES fidelity, timestamp flags, cursor secrets, embeddings | Accepted; embedding threshold open | 8 Dec 2026 |
| ADR-14 | Phase 1 review fixes: versions, audited permission writes, REST paging, safe reads, redaction | Accepted; item A closed by ADR-15, B and C need the owner | 8 Dec 2026 |
| ADR-15 | The application logs in as `ct_app`, not as the superuser owner | Accepted; item 1 amended by ADR-16 | 8 Dec 2026 |
| ADR-16 | Phase 2: open-foundry patches, pack, bridge and the Gate 2 wording | Accepted; known limits and open questions listed | 13 Dec 2026 |
| ADR-17 | Phase 3: build decisions | Accepted (Gate 3 passed 19 Dec 2026) | 13 Dec 2026 |
| ADR-18 | D13 fallback applied: the ERPNext sample is 500 purchase orders, not 1,500 | Accepted | 18 Dec 2026 |
| ADR-19 | Logic layer: rules L1–L33, measured Gate 4 results, lead-time ship decision | Accepted; follow-ups listed in the entry | 19 Dec 2026 |
| ADR-20 | Actions and ERPNext write-back: guard, service, measured Gate 5 | Accepted (Gate 5 passed 19 Dec 2026); follow-ups listed in the entry | 19 Dec 2026 |
| ADR-21 | Workbench: BFF, development sign-in, read-only role, actions through the action service | Accepted; Gate 6 partly run (G6.3, G6.6 pass; browser checks pending) | 19 Dec 2026 |
| ADR-22 | AI assistant: Claude behind a client protocol, offline replay, validation before any human sees a draft | Accepted; live eval NOT RUN (no credential provided by owner) | 19 Dec 2026 |
| ADR-23 | Knowledge layer: local embeddings, Postgres hybrid search, scope-hash row security, MCP server | Accepted; Gate 8 on a generated corpus; known gaps listed | 19 Dec 2026 |
| ADR-24 | Deployment: Terraform written and validated, not deployed; local reduced-scale load test | Accepted; Track B (AWS) NOT RUN by owner decision | 19 Dec 2026 |
| ADR-25 | Holds reach `ont`: the action service mirrors `on_hold` and `hold_comment`, and a backfill from the action history | Accepted (option a: column grant on the two hold columns); known gaps listed in the entry | 20 Dec 2026 |

Build order (not an ADR, recorded for traceability): P2P first. Phases 0–7, then Phase 8
(knowledge layer), then Phase 9. Decided 2 Dec 2026.

---

## ADR-0 — Development environment: WSL2 Ubuntu 24.04

**Status:** Accepted, 2 Dec 2026

**Context.** The kit assumes Linux: `make`, a bash format hook that calls `python3`,
Debian-slim images, frappe_docker bind mounts, and Linux paths in the spike. The
development machine runs Windows 11. It has no `make` and no `python3` on PATH, and its
C: drive is 99% full.

**Decision.** Develop inside WSL2 Ubuntu 24.04:

- The distro is installed on D: (`D:\WSL\Ubuntu-24.04`).
- The repo lives in the Linux filesystem (`~/src/p2p-control-tower`), never under `/mnt/<drive>`.
- Claude Code runs inside Ubuntu.
- Docker comes from Docker Desktop's WSL integration, with its disk image on D:.
- `.wslconfig` caps WSL at 12 GB RAM and 8 CPUs, with swap on D:.
- `/etc/wsl.conf` sets `appendWindowsPath=false`, so Windows Node/npm/corepack never shadow Linux tools.
- The toolchain is installed by `infra/scripts/wsl_bootstrap.sh`, which is idempotent and has a `--check` mode.

**Rejected.** *Native Windows:* needs GNU make, a `python3` shim and Git Bash for the
hooks, and frappe_docker bind mounts from NTFS are slow and permission-fragile.

**Consequences.** One environment matches CI and the AWS hosts. Files edited in the old
`D:\FDE Project\p2p-control-tower-kit` copy are not in the repo; the WSL copy is the only
working copy.

---

## ADR-6 — Postgres `ont` is the system of record; open-foundry holds the operational slice

**Status:** Accepted, 2 Dec 2026

**Context.** DESIGN §4 places the 15 object types in Postgres 17 schemas
(`raw`, `stg`, `ont`, `feat`, `ops`, `kl`). CLAUDE.md and BUILD_PLAN Phase 2 place the ontology in
our open-foundry fork, which runs its own Postgres+AGE, and Gate 3 requires "ontology holds full
BPI". The full history is 1,595,923 events and 251,734 PO items. The spike never measured
open-foundry's load throughput (`docs/OPEN_FOUNDRY.md`), and open-foundry is pre-1.0
(v0.4.1).

**Decision.**

1. **Postgres `ont` is the system of record** for every object, link, provenance row and the
   full BPI history, including the dirt. Features (`feat`), rules, models, the replay clock,
   exceptions (`ops`) and the knowledge layer (`kl`) read and write Postgres only.
2. **open-foundry holds the operational slice:**
   - the objects people act on: the ERPNext sample (about 1,500 POs / 5,000 items and their receipts, invoices and payments) and the live window;
   - Supplier, Legal Entity and Employee/System Actor;
   - open Exceptions and Actions.

   It provides the GraphQL/REST API, OpenFGA permissions, CEL preconditions and object versioning for that slice.
3. **`dataplane/bridge` syncs `ont` → open-foundry** one way, upserting by the deterministic
   key (`<type>:<source>:<natural key>`). It carries `_src_system`, `_src_record_id`,
   `_load_id`, `_loaded_at` and the provenance class of every property. open-foundry
   mutations made by actions flow back to `ont` through the action service's result, never by
   a second sync direction.
4. **Gates:** Gate 3's "full BPI with provenance" is verified in `ont`. Gate 2's throughput
   item (10,000 rows in under 60 s) is sized for the operational slice. If the slice grows past
   what open-foundry loads within budget, the slice shrinks; `ont` does not.

**Rejected.**

- *Everything in open-foundry:* loading 1.6M events this way is untested, AGE is not needed at this scale (DESIGN §4 uses recursive SQL), and analytics would depend on a pre-1.0 store.
- *Postgres only, no open-foundry:* this throws away the permission, precondition, versioning and AI-tool layer we chose it for. It remains the fallback in `docs/OPEN_FOUNDRY.md` if Gate 2 fails.

**Consequences.**

- Two stores hold some of the same objects. Keys are identical, `ont` wins on conflict, and a reconciliation test compares the slice to `ont` after every bridge run.
- Rule and model code never imports open-foundry clients.
- The provenance catalog test runs against `ont`; the bridge test asserts the provenance columns survive the trip.

---

## ADR-7 — One write path: open-foundry triggers `actions/`, which alone writes to ERPNext

**Status:** Accepted, 2 Dec 2026

**Context.** The spike's `HoldInvoice` manifest (`packs/p2p/actions/hold-invoice.yaml`)
sends a webhook straight to ERPNext with a hard-coded token (`token spike_key:spike_secret`)
and a loopback URL. CLAUDE.md rule 2 and DESIGN §7 require every ERPNext write to go through
`actions/`, with:

- a permission check, and a pre-check with an optimistic lock on ERPNext's `modified` field;
- an outbox and an idempotency key (`ct_action_id`);
- on-behalf-of checked again by the `ct_hooks` Frappe hook;
- a declared undo and a hash-chained audit record.

open-foundry also keeps its own audit trail, so two trails exist.

**Decision.**

1. **The webhook target is the action service, never ERPNext.** Every action manifest's side
   effect is `POST ${ACTIONS_URL}/actions/{ActionType}`, authenticated with `${ACTIONS_TOKEN}`
   (env templating from open-foundry patch 1). The body carries the open-foundry action id,
   the actor's identity from the authenticated session, the target object key and the
   params.
2. **The open-foundry action id becomes `ct_action_id`.** A retry or duplicate delivery from
   open-foundry maps to the same ERPNext document or change. The action service looks the id
   up before any write, exactly as DESIGN §7 step 5 says.
3. **The action service owns execution:** permission check (it does not trust open-foundry's
   decision alone), pre-check against `ont` and a fresh ERPNext read, outbox, retries,
   on-behalf-of, the ERPNext Comment, and undo.
4. **Failure semantics:**
   - The action service answers synchronously with `accepted` (outbox committed) or `refused` (permission or pre-check failure, with the reason).
   - On `refused` or a transport error, open-foundry's `rollback.onSideEffectFailure: ROLLBACK_ALL` reverts the object change.
   - Execution failures after acceptance appear as the Action's state (`failed`) and an exception in the workbench. open-foundry's object is then corrected by the action service's result write.
5. **Audit:**
   - The `actions/` hash chain is authoritative for every ERPNext write (DESIGN §7 "Audit record"), with S3 Object Lock anchoring.
   - open-foundry's audit covers ontology mutations.
   - Each record stores the other's id (`of_action_id` ↔ `ct_action_id`), so one action can be traced end to end.
6. **The workbench and assistant** create Actions through open-foundry (so FGA and CEL apply
   at the API edge) or directly through the action service. Either way, ERPNext is reached
   only from `actions/`.

**Rejected.**

- *Webhook straight to ERPNext (the spike's shape):* no outbox, no idempotency across retries, no on-behalf-of, no hash-chained audit, and a long-lived ERPNext secret inside a pack file.
- *Bypass open-foundry for actions entirely:* this loses FGA/CEL at the API edge and the "actions as AI tools" feature. It remains the documented fallback if Gate 2 fails.

**Consequences.**

- Permission is checked up to three times (open-foundry FGA/CEL, the action service, and the `ct_hooks` hook). This is intended defence in depth, and Gates 2 and 5 test each refusal independently.
- The spike's hard-coded token and URL are removed in Phase 2. Until then, gitleaks needs a scoped allow-list entry for that one spike file.
- `ReleaseInvoice` gains its missing side effect, permission precondition and second-approver rule over €10,000 (EXECUTION_PLAN G4).

---

## ADR-8 — Local object storage: SeaweedFS replaces MinIO

**Status:** Accepted, 2 Dec 2026

**Context.** BUILD_PLAN and CLAUDE.md use MinIO as local S3. Checked upstream on 2 Dec 2026:
the `minio/minio` GitHub repository is archived (last release `RELEASE.2025-10-15T17-29-55Z`),
the Docker Hub image is not published, and quay.io requires authentication.

**Decision.** Use **SeaweedFS 4.56** (`chrislusf/seaweedfs`, Apache-2.0, released 30 Nov 2026)
for local S3 in `core`, with bucket `ct-raw` created at start-up. The `s3` connector stays
boto3 against `S3_ENDPOINT`, so the code is identical for SeaweedFS locally and AWS S3 in
staging and prod. SQS event mode is verified only against real S3 and SQS in staging; locally
the connector uses listing backfill.

**Rejected.** *Build MinIO from its archived source:* no security patches. *Garage:* no bucket
event notifications, which the `s3` connector needs for event mode.

**Consequences.** Every mention of MinIO in the docs is read as SeaweedFS. Phase 0 task 0.7
and the smoke test in 0.9 use SeaweedFS.

---

## ADR-9 — CI runs integration on the standard GitHub runner

**Status:** Accepted, 2 Dec 2026

**Context.** Private repositories get GitHub's standard runner (2 vCPU, 7 GB RAM). The full
open-foundry stack plus ERPNext does not fit in that.

**Decision.** The PR pipeline runs lint, types, unit tests, gitleaks and the ERPNext image
build. The integration job on `main` starts the `core` and `erp` profiles only. The
open-foundry production-mode checks run locally at each gate, and their results are recorded
in the PR. A larger runner is a paid service, so it needs a separate decision.

**Consequences.** Gate evidence for `foundry` items is attached by hand until a larger runner
is approved.

---

## ADR-10 — Resolutions of the prompt-versus-docs gaps for the data-sources layer

**Status:** Gaps 1–4 accepted by the project owner on 3 Dec 2026 (BUILD_PLAN order, ADR-6,
ADR-8, pinned fork). Gaps 5–13 decided on 8 Dec 2026 under the owner's delegation (ADR-11): the
table below gives each outcome. The owner can supersede any of them.

**Context.** A later brief (the "data sources layer" prompt) restates Phase 0 and Phases 1–7
with different names, numbering and storage. Where it conflicts with `docs/DESIGN.md`,
`docs/BUILD_PLAN.md`, `docs/OPEN_FOUNDRY.md` or an accepted ADR, the documents win until an
ADR supersedes them.

**Decisions.**

| # | Brief says | Decision | Status |
| --- | --- | --- | --- |
| 1 | Fork is `syzygyhack/open-foundry` | Pinned fork is `KanavjeetS/open-foundry` at `v0.4.1` (`OPEN_FOUNDRY.md`); `syzygyhack` is the upstream remote only | Accepted |
| 2 | Local S3 is MinIO | SeaweedFS (ADR-8) | Accepted |
| 3 | Schemas `raw, stg, ont_bridge, kl` | `raw, stg, ont, feat, ops, kl` (DESIGN §4); `ont` is the system of record (ADR-6) | Accepted |
| 4 | open-foundry patches in Phase 6, after the data work | BUILD_PLAN order: patches and bridge in Phase 2, loader in Phase 3; the brief's Phases 1–5 map to BUILD_PLAN Phase 1 sub-gates | Accepted |
| 5 | Four provenance classes | Add the fifth class `planted` (trainer only, DESIGN §4); CI checks every column against `ont.property` | Accepted 8 Dec 2026. The CI check comes with the Phase 2 ontology load |
| 6 | Link chunks at embedding similarity ≥ 0.97 | Link only, never collapse. Add a numbers-and-dates signature check before any link, because 0.97 alone merged 1,982 of 2,000 hard negatives (DESIGN §11) | Accepted 8 Dec 2026. The numbers-and-dates guard is implemented in `dedup.py`. The embedding threshold is open (ADR-13, item 8) |
| 7 | Gate 0 needs CI green with open-foundry `/graphql` | ADR-9: CI runs `core` and `erp`; open-foundry checks run locally and go in the PR | Accepted 8 Dec 2026 (ADR-9) |
| 8 | Makefile targets `ingest-demo dq-report bridge reset` | Add as stubs that say which phase builds them; keep `reset-db` and `reset-learner` | Accepted and implemented. `bridge`, `reset` and `reset-learner` stop with the phase that builds them |
| 9 | "Write the code yourself" | `CLAUDE.md` model routing: Opus plans and reviews, Haiku codes, Sonnet wires, reviews are separate | Accepted 8 Dec 2026, as the owner's model routing rule |
| 10 | One `phase-N` branch per phase | `CLAUDE.md`: one feature per branch, one PR per phase built from feature branches | Accepted with a change, 8 Dec 2026: one `phase-N` branch per phase, pushed to main after the local tests pass, no PR per change (the owner's standing instruction). `CLAUDE.md` rule 9 updated to match on 8 Dec 2026 |
| 11 | `postgres_cdc` via logical replication | Add `wal_level=logical` when the CDC connector lands (Phase 4); watermark fallback first | Accepted 8 Dec 2026. Logical replication lands in Phase 4 |
| 12 | `make env` sets up `.env` | `make env` adds keys missing from an existing `.env`, clears comments that leaked into values, and never overwrites a real value | Implemented in Phase 0 |
| 13 | Target layout | `CLAUDE.md` layout, plus `dataplane/quality/` and `dataplane/cli.py` | Accepted 8 Dec 2026 as the target. Each is created when its first file is needed |

**Findings recorded during Phase 0 (not in the brief).**

- The open-foundry Postgres and the core Postgres both mounted the top-level volume
  `pg_data`. The foundry database started on the core cluster and could not authenticate its
  own user. The foundry Postgres now has its own volume, `foundry_pg_data`. The core volume
  `pg_data` is unchanged.
- `docker compose up --wait` counts a one-shot job that exits 0 as a failure. The Makefile now
  starts the stack detached and calls `infra/scripts/wait_stack.sh`.
- An inline `# comment` after `KEY=` in `.env.example` becomes part of the value. The example
  now puts comments on their own line, and the scripts treat a leaked comment as unset.
- Frappe picks the site from the `Host` header, so the backend healthcheck sends
  `Host: $ERPNEXT_SITE`.
- The production GraphQL endpoint refuses introspection, so the smoke test checks `__typename`
  with a token and checks that a request without a token gets no data.

**Consequences.** Decisions 1–4 change nothing already built. Decisions 5–13 are open; each
becomes an accepted ADR, or is dropped, when the project owner answers.

---

## ADR-11 — Row-level security and database roles for the data plane

**Status:** Accepted, 8 Dec 2026. The project owner asked for these two decisions to be made
(ADR-11 and ADR-12) and delegated the choice; the owner can supersede either. Item 2 is amended by
ADR-14: the ingest role now writes `raw` and `stg` only through `raw.accept_version`.

**Context.** Migration 0002 creates no roles, grants or policies. Any role that can read
`raw.manifest` reads every payload, and `ops.dead_letter` holds source values. DESIGN §7 already
requires row-level security, the principals set per transaction with `SET LOCAL`, and every view
created `WITH (security_invoker = true)`. This ADR applies that to the data plane.

**Decision.**

1. **Roles.** Two `NOLOGIN` roles, created by migration 0003:
   - `ct_ingest` writes `raw`, `stg` and `ops` through the connectors and the demo.
   - `ct_reader` reads `raw` and `stg`, and sees only what the row-level policies allow.
   Nobody logs in as either role. The service account is granted membership and runs
   `SET ROLE`, so no new password is created.
2. **Privileges.** `REVOKE ALL` on the `raw`, `stg` and `ops` schemas from `PUBLIC`. Ingest may
   insert and select in `raw` and `stg`, and read and write `ops`. It may not update or delete
   `raw.manifest`, `raw.manifest_acl` or `raw.acl_audit`. The reader may select `raw.manifest`,
   `raw.manifest_acl`, `raw.location_acl` and `stg.content`. It has no access to `ops`,
   `raw.location` or `raw.acl_audit`.
3. **Principals.** The application sets `ct.principals` (comma-separated) with
   `set_config(..., true)` inside its transaction, which is the same as `SET LOCAL`, and only
   after it has verified the user. `raw.ct_principals()` returns NULL when the setting is absent.
   Every policy compares against it, so no setting means no rows. Principal names may not
   contain a comma (a CHECK constraint).
4. **Row-level security** is enabled (not forced) on `raw.manifest`, `raw.manifest_acl`,
   `raw.location`, `raw.location_acl`, `raw.acl_audit` and `stg.content`. The reader sees a
   version only when its location grants one of the principals (ADR-12), its ACL rows only
   through that version, a content row only when some visible version carries its hash, and
   its own grant rows only. Ingest has policies for the operations it is granted.
5. **Not forced.** The table owner (the migration account) bypasses the policies. The
   application never connects as the owner. Superusers also bypass row-level security, so the
   application must not connect as a superuser; the tests check access with `SET ROLE`.
6. **Views.** None are added in this change. Any view added later is `security_invoker = true`
   (DESIGN §7).
7. **Operator tools.** `dq_report` runs as the owner and reads everything. That is intended for
   an operator and must not be given to a reader role.

**Consequences.** A reader must open a transaction and set the principals before it reads.
Revocation takes effect when the location is next ingested (ADR-12). Row-level policies add
a lookup per row; the location grant table is keyed by location and principal, so the lookup
uses its primary key.

---

## ADR-12 — Access is per location: a revoked permission reaches every version

**Status:** Accepted, 8 Dec 2026 (see ADR-11 for the delegation). Item 4 is amended by ADR-14:
the permission time is never later than now.

**Context.** The sink stored permissions per version and only synced the version whose content
hash matched. Narrowing a source's permissions therefore left every older version readable by
the old principals. A SharePoint permission change that comes with new content adds a new
version, so the old versions kept the wider set.

**Decision.**

1. **One current permission set per location.** `raw.location_acl (source_system, source_uri,
   principal)` holds the current principals of a location. `raw.location` (source_system,
   source_uri, `acl_as_of`) records when that set was taken. Access (ADR-11) is decided only
   from these tables, so every version of a location is visible to exactly the principals that
   hold the location's current permission.
2. **`raw.manifest_acl` is a snapshot.** It records the permissions a version was ingested
   under. It is lineage, not access control.
3. **Each accepted envelope sets the location's permissions** to its principals, in the same
   database call that writes the version (the SQL function `raw.accept_version`). Principals
   that are gone are deleted and new ones are inserted. Each change writes one `raw.acl_audit`
   row: granted or revoked, principal, location, load id and time.
4. **Ordering.** `acl_as_of` is the envelope's `modified_at`, or its `ingested_at` when the
   source has no modification time. An envelope older than `acl_as_of` is a stale replay: its
   version is stored, but the location's permissions are not changed. Equal times apply.
5. **Latency.** A revocation takes effect when its connector next reads that location. DESIGN
   §7 asks for 15 minutes, so a source that reports permission changes needs a schedule of 15
   minutes or less. That schedule belongs to the Phase 4 scheduler.
6. **Deleted at source.** A location's permissions are kept after its item is deleted at the
   source. A deletion rule is open (tombstones, ADR-10 open decisions).
7. **Migration.** Migration 0003 copies the latest snapshot of each location into
   `raw.location` and `raw.location_acl`.

**Consequences.** Revoking a principal stops that principal seeing all versions of the location
at once, and each change is audited. A permission change that the source does not report as a
change to an item stays invisible until the item is read again. That is an open item for the
SharePoint connector.

---

## ADR-13 — Triage decisions: back-dated rows, deletions, REST and XES fidelity, timestamp flags, cursor secrets, embeddings

**Status:** Accepted, 8 Dec 2026, under the owner's delegation (ADR-11). Item 8: the embedding model
is approved; the threshold is not set and waits for calibration.

**Context.** The review of the data-plane code (7 Dec 2026) raised design items that the code
could not settle alone. Each decision below states what the code does now, and what it does not do.

**Decisions.**

1. **Back-dated rows and old timestamps.** Phase 1 does not look back. A row or file whose timestamp
   is behind the saved cursor is not read on the next run. To pick one up, the operator resets that
   connector's row in `ops.cursor` and reruns. The sink skips content already stored, so the rerun
   adds only what is new. Phase 4 adds a configurable lookback for the scheduled runs. Accepted
   risk: a back-dated item stays missed until a reset. S3 `LastModified` has one-second precision;
   the same reset covers it.
2. **SharePoint deletions and cursor-only pages.** A delta entry marked `@removed` is recorded as a
   dead letter with the reason "removed at source; stored versions are kept". Nothing is removed,
   because stored versions are append-only (ADR-11). A page with a delta link and no items does not
   move the saved cursor, so the next run reads that page again; the sink skips the duplicates. No
   data is lost. The ADR-12 item stays open: a permission change with no change to the item is seen
   only when the item is read again.
3. **REST DONE.** DONE means caught up, not finished. The next run starts again at the first page,
   so items added later are read. Each run reads the whole API, and unchanged items are duplicates.
   A modified-since filter is a Phase 4 optimisation, if the API offers one.
4. **XES attributes.** Every event and trace attribute is kept in the payload, as text, and list
   attributes as lists. Types (date, int) are kept as written. Typed columns come with the Phase 3
   `stg` tables.
5. **Secrets in the saved cursor.** The cursor keeps the full next-page URL, because a rerun needs
   it to resume. Controls: `ops` is not granted to `ct_reader` (checked in `test_security_live.py`);
   URLs are redacted in `source_uri`, dead letters and the DQ report; a token-bearing URL is never
   logged. Accepted residual risk: a database owner can read a saved URL. When authenticated
   connectors are wired, the cursor keeps only an opaque page reference, or is encrypted.
6. **Timestamp quality (DQ1).** Follows DESIGN §4: `pre_2018` for dates before 2018-01-01, and
   `future` for dates after the load day. Tied timestamps are unchanged. Values are kept as written.
   This replaces the `pre_1990` rule, which did not match DESIGN.
7. **Near-duplicate links.** A pair is linked only when its numbers and dates match
   (`dedup.py`, implemented). Linked items are never merged. This is ADR-10 gap 6.
8. **Embedding model (approved) and threshold (open).** The approved model is
   `BAAI/bge-small-en-v1.5`: MIT licence (upstream BAAI), English, about 133 MB of weights, and it
   runs locally on CPU with no paid service. The embedding dimension (expected 384) and parameter
   count (about 33M) are to be confirmed from the model's `config.json` when it is pinned. Adoption
   needs the revision hash pinned and the weights downloaded with your approval, both in Phase 8.
   The 0.97 figure in DESIGN §11 was measured on other embeddings, so it is not carried over. The
   threshold is set in a later ADR (D3), calibrated on the planted near-duplicates and the hard
   negatives in DESIGN §11. Until then, Phase 1 links on MinHash with the numeric guard only.
9. **SharePoint permission-only changes (the ADR-12 open item).** A permission change with no change
   to the item may not appear in the item delta, and the design does not rely on it. Phase 1 accepts
   the gap: a location's permissions update when its item is next read. Phase 4 adds a scheduled
   permission sweep (default daily, a setting the owner can change) that re-reads each SharePoint
   location's permissions and applies them through the same accept call, so revocations reach every
   version within one sweep.

**Consequences.** The DQ report flags more dates: every pre-2018 date, not only pre-1990 ones.
`ts_quality` values change from `pre_1990` to `pre_2018` and `future`. The REST connector reads the
whole API on each run. Resets are documented in RUNBOOK. Open: the embedding threshold (item 8). The
ADR-12 SharePoint gap is accepted until Phase 4 (item 9).

---

## ADR-14 — Phase 1 review fixes: versions, audited permission writes, REST paging, safe reads, redaction

**Status:** Accepted, 8 Dec 2026, under the owner's delegation (ADR-11). Items A to C below need the
owner and are open.

**Context.** Task 1.9 asked for a code review and a security review of the data plane. Both ran on
8 Dec 2026 (on Sonnet, after the Opus limit was reached). Neither found a blocker. This ADR records
what was fixed, what needs the owner, and what is deferred.

**Fixed in this change** (migration `0004_review_fixes.sql` and the data-plane code):

1. **A file that changes back keeps every version.** The UNIQUE rule on location and content hash
   made A, B, A store only A and B, so the newest content was lost. The rule is dropped.
   `raw.accept_version` now stores a new version unless its content equals the location's latest
   version, or it replays a stored version (same content, source version and modification time,
   which is what a cursor reset reads again). The location row is locked first, so two writers of
   one location take turns.
2. **Permission changes are always audited.** `raw.accept_version` runs as its owner
   (`SECURITY DEFINER`, `search_path` fixed to `pg_catalog, pg_temp`). `ct_ingest` keeps `EXECUTE`
   and its reads, and loses insert, update and delete on `raw.manifest`, `raw.manifest_acl`,
   `raw.location`, `raw.location_acl`, `raw.acl_audit` and `stg.content`. It can no longer change a
   permission, or write an audit row, outside the function. It still writes `ops` directly.
3. **The permission time is never in the future.** It is the envelope's modification time (or
   ingest time), capped at the current time. A source clock years ahead would otherwise have frozen
   the permissions against every later revocation. Existing future times are set to now.
4. **Dead letters carry the cursor position** (`ops.dead_letter.cursor_position`, CONNECTORS rule 4).
   The runner redacts the cursor, the error and the source URI before it writes a dead letter.
5. **Redaction** moves to `ct_dataplane/redact.py`. It also splits parameters on `;`, and redacts the
   exact names `code`, `pwd`, `jwt` and `ticket`. Every URL inside an error text is redacted.
6. **REST paging.** A next link must keep the start URL's scheme, host and port. A page already read
   in the run stops the stream. A run reads at most 10,000 pages, then resumes at the next page on the
   following run. A stopped stream keeps the last page and adds a dead letter saying why. Any failure
   of one page (not only `OSError` and `ValueError`) is a dead letter. A refused redirect no longer
   shows its target's token. The guard also refuses NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`), 6to4
   (`2002::/16`) and IPv4-compatible (`::/96`) addresses.
7. **One cursor per connector instance.** `run_incremental` takes a `stream`. Two instances of one
   connector type must use different streams. `run_pass` refuses two of one type.
8. **Safe file reads.** File connectors read with `read_regular_file`: `O_NOFOLLOW` (a link swapped in
   after listing is refused), `O_NONBLOCK` and a regular-file check (a pipe or device is refused
   without blocking), and a 256 MiB cap. S3 reads stop at the same cap. Not covered: a link swapped
   in for a parent folder during the window between listing and reading.
9. **A principal may not contain a comma.** `Envelope` refuses it, and `raw.accept_version` checks
   every principal before it writes any table (the snapshot table had no such check), because
   `ct.principals` is comma-separated.
10. **Follow-up review of these fixes** (same day, no blocker):
    - `make db-migrate` applies every migration file in one transaction. Because 0003 is re-run
      before 0004, separate sessions briefly brought back the old function and the ingest role's
      direct writes, and left them in place if 0004 failed.
    - A REST page whose URL was changed by redaction keeps a 16-hex-digit SHA-256 of the real URL
      in its `source_uri` fragment, so pages that differ only in a redacted value (a page token)
      stay separate locations instead of one location re-stored on every run.
    - The ingest role's row policies are read-only; the leftover write policies are dropped.
    - The permission time is taken after the location lock, so a writer that waited is not beaten
      by an earlier clock reading.
    - The origin check treats `https://h/` and `https://h.:443/` as one origin.
    - The cycle check keeps URL hashes, not URLs.
    - Redaction cuts user-info on the raw text, so a password containing `?` or `#` is not shown.
    - The ERPNext and MySQL connectors turn a refused file into a record dead letter.
    - `read_regular_file` refuses to run where `O_NOFOLLOW` does not exist, and checks the file
      type before opening it.

**Needs the owner (open):**

- **A. Non-superuser login.** The demo and tests log in as the database owner, which is a superuser.
  `SET ROLE` applies the policies, but `RESET ROLE` returns to the superuser, and the
  `SECURITY DEFINER` function runs as that owner. ADR-11 item 5 is therefore not met yet. Fix: a
  `LOGIN` role without superuser, a member of `ct_ingest` only, used by the application, and a
  non-superuser owner for the function. This needs a new password in `.env`, which the owner creates.
- **B. Who sets the principals.** `ct.principals` is set by the caller. Any session can claim any
  principal, and a value set without `true` (transaction-local) stays on a pooled connection. Before
  a reader path exists, the design must make the principals come from a verified session: for
  example a definer function that reads them from a server-side session table, and a reader login
  that only the middleware holds. To be decided with the first reader (assistant or API).
- **C. defusedxml for XES and OCEL.** The XML is parsed with the standard library. Python 3.12 with a
  current expat does not fetch external entities and limits entity expansion, but `defusedxml`
  refuses such documents outright. Adding it is a new dependency, so it needs approval.

**Deferred (accepted for Phase 1):**

- A file with a future modification time moves its connector's cursor ahead, so files changed later
  with an earlier time are skipped until a reset (RUNBOOK). Phase 4: cap the cursor at the load time.
- Text with a NUL character cannot be stored as `jsonb`; the write fails and is dead-lettered.
  Phase 3: store such text as a blob.
- The runner retries every sink error, including permanent ones; it only costs attempts.
- A REST page that fails every time (404, 410) stops that stream on every run; the dead letters
  show it. SharePoint does not yet honour 429 and Retry-After. Both with the Phase 4 scheduler.
- DNS rebinding is not caught by the guard; the deployment's egress policy is the second layer.
- A secret in a URL path (not the query) is not redacted.
- Docling converts documents in the ingest process. Phase 9 isolates converters.
- The DQ near-duplicate pass compares pairs and will be slow on large volumes (Phase 3).
- To verify in Phase 3 and 4: ERPNext time zones, quote handling in `db.py`, and a half-written last
  line in the CDC change file. `dedup.ExactIndex` is unused outside tests; the Phase 3 loader uses it
  or it is removed then.

**Consequences.** Version counts can grow when content returns to an earlier state, which is the
intended history. The ingest role has less power. Every permission change has an audit row. The
superuser login (A) was the main remaining gap; ADR-15 closes it.

---

## ADR-15 — The application logs in as `ct_app`, not as the superuser owner

**Status:** Accepted, 8 Dec 2026. The owner asked for it ("Yes, set it up") after ADR-14 item A.

**Context.** The demo logged in as the database owner `ct`, a superuser. `SET ROLE ct_ingest`
applied the grants and row policies, but `RESET ROLE` returned to the superuser, and
`raw.accept_version` (`SECURITY DEFINER`) ran as that superuser. ADR-11 item 5 was not met.

**Decision.**

1. **`ct_app`** is the application's login (migration `0005_app_login.sql`): `LOGIN`, not a
   superuser, no `CREATEROLE`, `CREATEDB`, `REPLICATION` or `BYPASSRLS`, at most 20 connections,
   and a member of `ct_ingest` only. After `RESET ROLE` it has the ingest rights and nothing more,
   and it cannot `SET ROLE` to the owner, the writer or the reader role.
2. **`ct_writer`** owns `raw.accept_version`. It is `NOLOGIN`, no role is a member of it, and it
   holds only the table rights the function needs, under row policies of its own. The function no
   longer runs as a superuser.
3. **The password** is a random local value in `.env` (`PG_APP_PASSWORD`), filled by `make env`
   like the other local-only secrets, and applied by `make db-migrate`
   (`infra/scripts/db_app_role.sh`). It is never printed, never on a command line, and never in a
   migration file: psql reads it from the environment with `\getenv`. CI gets its own in the same
   way, since it runs `make env` before `make up-erp`.
4. **Who uses which login.** The data plane (`make ingest-demo`, `connect_app`) uses `ct_app`. The
   owner login (`PG_USER`) is kept for migrations and operator tools: `make dq-report` (ADR-11 item 7)
   and the live tests that check row security with `SET ROLE`.

**Consequences.** An application bug or injection can no longer reach superuser rights or rewrite
history. `make db-migrate` stops with the fix ("run `make env`") when `PG_APP_PASSWORD` is empty.
Staging and production (Phase 9) use the same roles, with the password from the secret store instead
of `.env`. ADR-14 item B (who sets a reader's principals) is still open.

**Review, 8 Dec 2026** (Opus `code-reviewer` and `security-reviewer`): no blocker or important
finding. Fixed from the minor ones: `db_app_role.sh` reads `.env` the way the Python code does
(drops a trailing ` # ...`, spaces and a CR), and turns statement logging off for its session so a
failed `ALTER ROLE` never writes the password to the server log; a refused `ct_app` login raises
`MissingAppLoginError` naming `make db-migrate`, and `make ingest-demo` checks the password before
its S3 and Docling work; the smoke test also checks that `ct_writer` cannot log in or bypass row
security. Left as is: `PUBLIC` keeps `CONNECT` and `TEMP` on the database, which is harmless here
(`pg_temp` is last in the function's `search_path`, and `PUBLIC` cannot create in `public` on
Postgres 17).

---

## ADR-16 — Phase 2: open-foundry patches, pack, bridge and the Gate 2 wording

**Status:** Accepted, 13 Dec 2026. D1–D10 were approved by the owner on 9 Dec 2026 ("Approve
all", `docs/phases/PHASE_2_PLAN.md`); the later owner decisions are dated below. Gate 2 passed on
13 Dec 2026 (56 of 56; evidence in RUNBOOK "open-foundry"). Amends ADR-15 item 1.

**Context.** Phase 2 runs open-foundry in production mode with the `p2p` pack and loads it from
`ont` (ADR-6). The fork at `v0.4.1` could not do this as shipped: webhook bodies were sent
literally, effect values became strings, every object read was consent-checked, there was no bulk
load path, and precondition refusals were not audited (PHASE_2_PLAN findings F1–F10). Building the
pack and the bridge raised further choices that the plan had not settled.

**Decision — D1 to D10 as built.**

| # | Outcome |
| --- | --- |
| D1 | Patches on fork branch `ct-patches`, tagged `v0.4.1-ct.1` (`601c2e3`), then `v0.4.1-ct.2` (`30e1e96`, owner approved: a failed webhook now undoes the action, which Gate 2 found broken). The submodule pin moved to the tag on `phase-2` only; it reaches `main` when Gate 2 is green, otherwise it goes back to `a34d944` (OPEN_FOUNDRY.md) |
| D2 | Patch 4: `POST /api/v1/bulk/upsert` over an atomic `bulkMutate`, callable only by the `ct-bridge` client with role `bridge` in tenant `ct` (API.md) |
| D3 | Gate 2 tests the webhook at the `actions/` boundary with the contract mock `tests/mocks/mock_actions.py` (compose service `mock-actions`). The ERPNext leg is Gate 5. BUILD_PLAN Gate 2 is reworded (below) |
| D4 | Migration `0006_ont.sql`: `ont` tables for the 15 types plus `organization`, `ont.property`, `ont.external_id`, role `ct_bridge`. The seeded fixture (`bridge/fixture.py`, seed 20261209) fills them in Phase 2 |
| D5 | Body and header values are bare dot-paths (`invoice.erpName`, `action.id`); `${NAME}` only in URL and headers and only for `WEBHOOK_ENV_ALLOWLIST` (`ACTIONS_URL`, `ACTIONS_TOKEN`); no params or object fields in the URL; one pass, no re-resolution |
| D6 | `admin` holds no `can_*` relation and is refused every business action. `RELATIONSHIP_GRANTER_ROLES=ct_fga_granter` (held by nobody), so `admin` cannot grant itself a role tuple |
| D7 | `pack.yaml` `consent.exemptObjectTypes` lists every type except Employee and Email, which stay consent-gated (`CONSENT_DIRECT_CARE_EXEMPTION=false`) |
| D8 | Over €10,000, `ReleaseInvoice` needs `params.secondApproverId` set and different from the releaser. The real second-approver check is in `actions/` (Phase 5) |
| D9 | Patch 5: precondition refusals write a denied audit record |
| D10 | `make foundry-auth` (`infra/scripts/foundry_auth.py`) creates the realm roles, one `ct-*` test user per role plus `ct-nobody` (no role), `ct-ap-manager-2` (second approver, D8) and `ct-fga-only` (FGA allows, CEL refuses), and the `ct-bridge` client. Random passwords and the client secret are written to `.env` by `make env`, never printed. The upstream `admin-test` and `dr-test` users are disabled |

**Decision — Gate 2 wording.** BUILD_PLAN Gate 2 now reads "the webhook reaches the `actions/`
endpoint (a contract mock in Phase 2) with the **real** invoice name" instead of "the mock
ERPNext" (D3, ADR-7). The 10,000-row item is timed end to end with `make bridge` on the fixture:
10,301 objects, 17,288 links and 10,300 organisation tuples (the plan's "about 12,000 links" was an
estimate; the fixture count is 17,288).

**Decision — later owner choices.**

1. **Organisation is a property, not a link.** Every bridged type has `orgId: ID! @indexed` instead
   of the plan's `BelongsTo` link. An ODL link has one `from` type, so `BelongsTo` meant 15 link types
   and about 10,000 more link writes in the 60 s budget. The bridge is the only writer of the
   `(organization:<orgId>, org, <type>:<id>)` tuples; patch 4 mints none for them.
2. **Keys use `.`** (`inv.fixture.000001`), not `:` (12 Dec 2026). OpenFGA rejects `:` and `#` in
   object ids. This deviates from DESIGN.md:119 and ADR-6 §3 (`<type>:<source>:<natural key>`); patch
   4 refuses `:` and `#` in ids (`400 INVALID_ID`).
3. **`ct_app` is a member of `ct_bridge`** (`WITH INHERIT FALSE, SET TRUE`, migration 0006). This
   changes ADR-15 item 1 ("a member of `ct_ingest` only"): `ct_app` gets no `ont` rights by
   inheritance and reaches `ct_bridge`'s read-only `SELECT` on `ont` only through `SET ROLE`.
   `RESET ROLE` returns it to the ingest rights.
4. **`ct_reconcile` is a read-only login on open-foundry's Postgres.** Reconciliation and the
   write-back pre-read use it: `SELECT` on the pack's object and link tables only, no default
   privileges, granted by `make foundry-auth`, password `CT_RECONCILE_PASSWORD` from `make env`.
   The REST API cannot serve this: the bridge's account has no `viewer` tuples, and REST lists are
   capped by OpenFGA ListObjects. Keycloak and OpenFGA share that database, which is why no broader
   grant is given.
5. **Hold-back rule, with `--ont-wins`.** Until Phase 5 writes action results back to `ont`,
   actions change `Invoice.onHold`, `Invoice.holdComment` and `PurchaseOrder.status` in open-foundry
   only. An unchanged `ont` row is never re-sent (`ontHash` compare), so the action's value stays.
   A row is held back (`held_back`, a warning, exit code unchanged) only when an action changed it
   (its current open-foundry values no longer hash to its stored `ontHash`), `ont` changed too and
   a write-back field differs. A source change to an untouched row is sent. Equal hashes with
   different write-back values are `pending_write_back` and count as clean. Holding is best effort:
   the values are read just before each type is sent, so an action made in that window can still be
   overwritten until the route supports a conditional upsert. A held row is frozen as a whole.
   `make bridge BRIDGE_ARGS=--ont-wins` sends held rows anyway. This departs from ADR-6's "`ont` wins
   on conflict" until Phase 5, when write-back makes the two agree.
6. **Bulk upsert, the six design choices** (patch 4):
   1. The bridge sends `ontHash`, computed without `_load_id` and `_loaded_at`, and uses
      `compareProperty: "ontHash"`; `loadedAt` in open-foundry means "last load that changed the row".
   2. The pack's object→organisation relation stays `org`, so the bridge is the only tuple writer; an
      existing tuple counts as success.
   3. A many-to-one link that must move to a new target fails its batch with `409` in Phase 2.
   4. No AGE graph-mirror writes and no per-row events for bulk loads.
   5. A row soft-deleted in open-foundry is revived when the bridge sends it again (`ont` is the
      system of record).
   6. OpenFGA object ids are global across tenants. Acceptable while `ct` is the only tenant; the
      route refuses tuple minting for more than one bulk tenant.
7. **Local Keycloak admin recreated** (13 Dec 2026). The local Keycloak `master` admin password no
   longer matched `KEYCLOAK_ADMIN_PASSWORD` in `.env` (Keycloak reads it only when it first creates
   the admin). With the owner's approval, only that user's rows were backed up to `spike_backup` and
   deleted, so Keycloak recreated it from `.env`. The `openfoundry` realm was not touched. RUNBOOK
   "open-foundry" has the procedure.
8. **Spike tables kept in `spike_backup`.** The spike pack's tables (`invoice`, `supplier`,
   `billed_by` and their history) and copies of the schema ledger and registry were moved to schema
   `spike_backup` in open-foundry's Postgres, so `p2p` could register. The same schema holds the
   backed-up Keycloak admin rows, **including its old credential row**. Drop `spike_backup` once the
   owner approves (rule 10: deleting data).

**Known limits (accepted for Phase 2).**

- **Pack schema changes are blocked.** The schema version the pack registers is hard-coded to 1, so
  a changed pack schema cannot register a new version. Fix before Phase 3.
- **Deletes and link re-targets are not bridged.** The route has no delete operation. A row deleted
  in `ont` shows as `orphaned` (not clean); a many-to-one re-target fails with `409`. Fork patch 4b
  (`deleteObject`/`deleteLink`, or `replaceExisting`) is planned as the first Phase 3 fork task and
  needs the owner's approval. The operational-slice filters of ADR-6 wait for it; Phase 2 bridges
  every row of the bridged types.
- **OpenFGA limits an object string to 256 characters** (`type:id`). A longer id is written, but its
  tuple fails and is counted in `tuples.failed`. Keys are capped at 200 characters.
- **Exception keys use lowercase rule ids** (`exc.r1.<object key>`), while `rule_id` is uppercase
  (`R1`); the key check in 0006 allows `[a-z0-9]+` only.
- **The fork's parser warns `UNKNOWN_CEL_VARIABLE`** on every property access and method call (it
  extracts member names as variables), so the warning is false on valid manifests.
  `packs/p2p/scripts/check_actions.mjs` replaces it with its own root check (`UNKNOWN_CEL_ROOT`) and
  fails on every other warning.
- **Two flaky fork tests:** the Postgres hard-delete test can lose a deadlock (passes on rerun), and
  the `search-latin1` test can fail in teardown. Neither touches a patched path.
- **CEL sees only `actor.id`, `roles` and `type`**: value limits and the second approver are
  enforced again by `actions/` in Phase 5 (F7, D8). `RaisePurchaseOrder` and `OpenSupplierQuery`
  have no ontology effects in Phase 2 (webhook only); the objects arrive from ERPNext via `ont`.

**Open questions for the owner.**

- Three-way match tolerance: ±1 for rounding (ONTOLOGY_P2P document) or 2% / €50 (DESIGN.md §6).
- ADR-14 item B (who sets a reader's principals) and item C (`defusedxml`) are still open.
- Dropping `spike_backup` (above) and fork patch 4b (above).

**Consequences.** open-foundry enforces FGA, CEL and consent in production mode, and writes an
audit record for every refusal and every bulk batch. Patched code runs only from the fork tag, so
upstream merges must be rebased onto `ct-patches`. `ont` stays the system of record; open-foundry
can hold newer action values until Phase 5. A pack schema change needs the version fix first.

## ADR-17 — Phase 3: build decisions

**Status:** Accepted (Gate 3 passed 19 Dec 2026, 50 of 50). Owner answers are dated 13 Dec 2026.

1. **Three-way match tolerance is ±1** (owner, resolves the ADR-16 question). DESIGN.md §6 said
   2% or €50; ONTOLOGY_P2P says ±1 for rounding, and the owner chose the latter.
2. **Orders of a second company are planted and sampled.** Every two-way-match line in the BPI data
   (1,044) belongs to `companyID_0003`; the configured company `companyID_0000` has none, so the
   two-way test cases had no candidate. The planter's base orders are those of the configured
   company plus any order with a two-way-match line. The sampler reads a forced (planted or decoy)
   order whatever its company; its random draw still comes from the configured company only.
   ERPNext books every sampled order under the one configured company, so for these few orders the
   ERPNext company differs from `ont.purchase_order.company`.
3. **Planter relaxations, smallest that let the 50 public cases be chosen** (spec 4.2 and 4.3 as
   written left no candidate for several shapes; the owner's rule was "smallest reasonable
   relaxation, recorded"):
   1. Relaxation 1 is item 2 above (second company).
   2. **Suppliers need at least 2 orders, not 5.** With every non-`OK` timestamp still excluding an
      order, 5 left one two-way order for the 8 two-way cases; 2 leaves 16. (Allowing `TIED` instead
      was tried and dropped: `TIED` fires DQ1, and the projection skips `TIED` documents, so 20 forced
      orders fell outside the sample.)
   3. **Consignment lines may be valued at zero**, in the planter and in the sampler alike. Every
      consignment order has one, and the positive-value rule removed all 6,616 of them. Other flows
      still need a positive value. The ERPNext projection books such a line at rate 0.
   4. **New knowable rule `gr_posted`.** The consignment control (C-R1-3) has no invoice, so its
      knowable time is the goods-receipt posting time; `max_gr_invoice` needs an invoice.
   5. **A candidate whose fire rule already fires is skipped.** The eligibility SQL cannot see the
      rules, so `select` evaluates each planted candidate before the change and takes the next ranked
      one when the case's fire rule is already present (it was for P-R2-2, P-R8-1..3 and P-DQ-2).
   Result: 50 of 50 public cases chosen, applied and checked (30/30 planted, 20/20 controls); every
   forced order is inside the sample population.
4. **The projection reads the population as the sampler did.** `project --stage input` checks each
   sampled order against the population; it passes the sample's own order keys as `forced`, so the
   11 planted orders of the second company are found and every other population rule still applies.
   Sample: 1,500 orders of 55,508, 5,030 items; input 4,608 receipts, 4,086 invoices, 3,259 payments.
5. **Masters create users as an import.** Frappe refuses more than 60 new users a minute unless
   `frappe.flags.in_import` is set, which is what its own Data Import does. `masters.run` sets the
   flag for the user inserts only and restores it, even on error.
6. **`ct_hooks` is baked into the ERPNext image** (`erpnext/Containerfile`), so a change to it needs
   `make build-erp` and `make up-erp` before a bench call sees it. The image tag stays `v16.61.0`.
7. **`ct_hooks` host tests run apart** in `make test-py` and CI: they share file names
   (`test_run.py`) with the workspace suites, so one pytest collection cannot hold both.
8. **Rotation key format.** `rotate.py` makes the new `encryption_key` as 32 random bytes in URL-safe
   base64, the format of `Fernet.generate_key()`, because `cryptography` is not on the host.

## ADR-18 — D13 fallback applied: the ERPNext sample is 500 purchase orders, not 1,500

**Status:** Accepted. The owner pre-approved the D13 fallback (`docs/phases/PHASE_3_SPEC_PROJECTION.md`
section 10). This ADR records that it was applied, on 18 Dec 2026.

1. **The sample is 500 purchase orders.** The D13 stop rule applies: after the first 500 documents
   the load fell below 1 document per second. On the laptop the 13,453-document load fell to about
   0.3 new documents per second, about 5.7 s per Purchase Invoice on BPI's large multi-line orders.
   A profile showed the time is ERPNext's own mapping, validation and submit, not a missing index.
2. **The sample was redrawn** with `python -m ct_loader.sample --size 500`: 500 purchase orders,
   1,524 items, and all 204 forced POs fit.
3. **The 1,500-order sample and the partial site backup are kept** in
   `data/work/backups/pre-d13-size1500/`.
4. **The size is one constant.** `SAMPLE_SIZE = 500` in `tests/gate3/gate3_support.py` is used by
   the G3.10 and G3.9 order-count checks. The G3.10 item check is 1,400 to 1,650 items (1,524 at
   500 POs).

**Consequences.** G3.10 is checked at 500 orders, not 1,500. A 1,500-order load needs roughly half
a day of machine time.

## ADR-19 — Logic layer: rules L1–L33, measured Gate 4 results, lead-time ship decision

**Status:** Accepted, 19 Dec 2026, for the Phase 4 build (task 4.23). Follow-ups are in item 9.
The plan is `docs/phases/PHASE_4_PLAN.md`. Its section 2 holds the full reasoning; the reasons
below are short. Numbering: the plan calls this "ADR-18", but ADR-18 is the Phase 3 sample-size
entry, so this is ADR-19. The plan text is not edited here.

Basis labels: **measured** = a value from the full dev data run (251,734 items) or a test run;
**computed** = arithmetic on measured values; **inferred** = a reading that was not checked per case.

1. **Decisions L1–L33** (plan section 2, one line each):

| # | Decision | Reason |
| --- | --- | --- |
| L1 | Tolerance T = €1.00 absolute, from `packs/p2p/settings.json` (env `CT_MATCH_TOLERANCE_EUR` overrides). Fires iff abs(gap) > T; integer cents in the engine | Owner decision O1; ontology document ±1; cents make the boundary exact |
| L2 | Rule semantics are PHASE_3_SPEC_PROJECTION §4.1, plus the clock rules of §3.1 | The answer key is built from §4.1; same result on all 50 public cases (§8.4) |
| L3 | An event is visible iff `occurred_at <= as_of`; a document iff its own time is `<= as_of`. Cancelled invoices are ignored at every clock | §4.1 ignores cancelled invoices everywhere; min-based facts then need only `<= as_of` |
| L4 | Every timestamp comparison is strict; equal timestamps never fire a compliance rule (they are DQ1 TIED) | One rule everywhere; the planter makes ties only in P-DQ-3 |
| L5 | Later documents: R2 counts "no visible GR" as after the clearing; R1 (BPI) needs a visible invoice and GR; R4, R5, R7 need the PO-create time visible; R6 counts a not-yet-visible GR or invoice as later | Matches the planter's `knowable_at`; without the R1 rule, invoice-before-receipt items fire early |
| L6 | R1 receipt side = Σ GR value when every visible GR has one, else the item's net value. Sim: an invoice with no visible GR fires `MISSING_GOODS` | Ontology rule 3; reproduces the loader's 67 HOLD orders (G4.5) |
| L7 | R3 number match: equal after trim and lower-case; or equal digit strings after removing non-digits and leading zeros; or similarity >= 0.8 | P-R3-3 needs leading zeros stripped; CR1 aligns the trainer's `rules.py` |
| L8 | R3 pairs on the same `supplier_id`, and on the same non-NULL `legal_entity_id` across suppliers when `resolve_entities` is true (default). Gate 4 runs both | DESIGN §10: P-X-1 is planted to be missed until suppliers resolve through their LEI |
| L9 | Object stays `ont.exception`; evidence, priority, clock history and action go to `ops.exception_detail`; transitions to append-only `ops.exception_event`. Key `exc.<rule>.<subject>`; the 83 loader DQ1 rows are adopted | No pack change (ADR-6); one open exception per rule per object (DESIGN §4) |
| L10 | Lifecycle: first fire → OPEN; still firing keeps status and updates values; no longer firing → RESOLVED by the engine; firing again → OPEN, counted as reopened. DISMISSED and user-RESOLVED are never changed by the engine | DESIGN §6 open and close as the clock moves; human labels must survive |
| L11 | Subject: R1, R2, R4, R6, R7 and DQ1 on events → `po_item`; R3, R8 and DQ1 on reused IDs → `invoice` (the later one); R5 → `purchase_order` (the later one) | The object a person acts on; matches the planter's targets |
| L12 | Packages: `zen-engine` 2.1.x and `lightgbm` 4.x in `ct_logic`; `pm4py` 2.7.x in `ct_conformance` only. No dataset downloaded | CLAUDE.md pins Zen and pm4py; DESIGN names LightGBM |
| L13 | Zen evaluates one JSON per rule (first hit, unary cells, precomputed inputs). `ct_logic.reference` is a Python twin; CI runs fixtures through both; Gate 4 compares full exports | DESIGN §6 (one JSON per call); the twin catches drift and is the fallback for L12 |
| L14 | `logic/rules/manifest.json` gives each rule a version and file SHA-256; `rule_version = "<RULE>-<version>+<sha256[:8]>"`; a test fails when a file changes without a manifest update | Any flag can be replayed and explained; no unversioned edit |
| L15 | Thresholds in `settings.json` (shared with the planter); severity in the Zen tables; priority, risk and model settings in `logic/config/logic.json`; activity names in `logic/config/activities.json` | Each number in one place; decision tables stay the editable rule surface (DESIGN §8) |
| L16 | Severity bands (full table in plan §2): R1 gap and R6 impact HIGH >= €1,000, MEDIUM >= €100; R2 HIGH >= €10,000, MEDIUM >= €1,000; R4 and R8 HIGH >= 30 days, MEDIUM >= 7; R5 by excess; R7 by status; DQ1 LOW | DESIGN §6 severity drivers; round numbers a reviewer can check |
| L17 | Priority = value at risk × severity weight (HIGH 3, MEDIUM 2, LOW 1) × rule weight (DQ1 0.1) × 0.5^(age in days / 30); age runs from the evidence time to `least(as_of, data end)`. Inbox sums per PO | DESIGN §6 formula; the data end keeps the `end` clock from decaying every score to 0 |
| L18 | One `ops.clock` row (FROZEN or STEPPING; `end` = 9999-12-31). Each run fully recomputes features at its `as_of`, with no incremental state | Determinism (G4.3); the clock can be frozen, advanced or rewound |
| L19 | `feat.item_facts` caches clock-independent first times; rebuilt when a content fingerprint of the `ont` tables changes | First times are minima; planting changes content but not `_load_id` |
| L20 | Each snapshot carries `feature_classes` (from `ont.property`) and `relies_on_synthetic`; `feat.property` catalogs every new column (class `derived`) | "Provenance on every field"; the Phase 7 assistant must label synthetic facts |
| L21 | Recommended action stored, never executed: R1 and R3 → HoldInvoice; R2, R4, R6 → OpenSupplierQuery; R5 → ApprovePurchaseOrder; R7, R8, DQ1 → none | Ontology rule 3 maps R1 to HoldInvoice; Phase 5 executes through `actions/` (ADR-7) |
| L22 | R5 split: two APPROVED POs with the same supplier and creator, order dates within 7 days, each within its own approver's limit, sum above the greater limit. One exception on the later PO; over-limit wins on the same PO | §4.1 says "the approver's limit" (singular); `greatest` avoids flagging a split one approver could sign whole |
| L23 | R7 on the sim log: the requisitions linked to the PO; OK iff one is APPROVED and created at or before c; else REJECTED, AFTER_PO or NOT_APPROVED; none visible → NONE | §4.1's "existing counts as approved" is stated for BPI only; ontology rule 1 asks for an approved requisition |
| L24 | `po_item.material_id` NULL is not a service item | §4.1 excludes only `Service`; unknown is not evidence of a service |
| L25 | Declare checks D1–D7 write `feat.conformance_violation` for the PO page; they are not exceptions | R2 and R4 already raise the flags; a second exception would double the inbox |
| L26 | Supplier risk: 13 weighted factors summing to 100; rates smoothed with prior strength k = 100; score 0–100 (2 dp); bands GREEN < 30, AMBER < 60, RED; snapshot per `as_of` | DESIGN §6; k = 100 stops a one-order supplier from topping the scorecard (§8.3 test) |
| L27 | Lead time: train on items created 2018-01-01 to 2018-07-01; embargo = ceil(train P90) days; test from max(2018-09-01, 2018-07-01 + embargo); LightGBM quantile, single thread, fixed seed. Ships only if pinball loss beats the supplier-median baseline at P50 and P90 | DESIGN §6 validation protocol; deterministic; no model ships without a gain |
| L28 | pm4py lab in `ct_conformance.lab` only: token replay of top variants against four reference nets; alignments with a 10 s limit; report to `data/work/conformance/`; in no gate | AGPL kept out of the logic path (ADR-5); labs are teaching material |
| L29 | New role `ct_logic` (NOLOGIN; `ct_app` gets it `WITH INHERIT FALSE, SET TRUE`): SELECT on `ont`; INSERT/UPDATE on `ont.exception`; UPDATE of the four supplier columns; full rights on its `feat` tables; no DELETE on `ont`; nothing on `trainer` | ADR-11 and ADR-15 pattern; the planted answer stays invisible to the engine |
| L30 | Migration `0011_logic.sql` (0008–0010 belong to Phase 3) | Ordered apply by `make db-migrate` |
| L31 | Gate 4 scoring: the learner exports `data/work/logic/exceptions-<as_of>.jsonl`; the trainer repo's scorer reads it with the key and prints counts only; matching by the items and POs each case touches | The key never enters this repo; `ct_logic` never reads `trainer` |
| L32 | No rule change to meet the inbox target (< 200 open PO groups per analyst; 5 analysts in `logic.json`). Volume is reported; only priority weights and the inbox filter may be tuned | §4.1 is binding; volume is a presentation problem (DESIGN §6) |
| L33 | Nothing costs money: no AWS, no paid service, all work local | Lead constraint; D14 of Phase 3 |

2. **Measured numbers** (full dev data, 251,734 items; first full run unless stated).

| Measure | Result | Basis |
| --- | --- | --- |
| Full end-of-data tick (all rules, risk, declare, export) | 642 s, 677 s, 751 s; first run 891 s (14 m 51 s) | measured. Plan budget under 10 min; stop rule over 20 min |
| Likely cost | the per-candidate Python decide loop, over about 330,000 candidates | inferred; not profiled. Decision: accept for now, optimize only if needed |
| Lead-time training | 34 s (budget 5 min) | measured |
| Other §10 budgets (`item_facts` rebuild, R3 pairs, Python RSS, pm4py per flow) | not recorded in this ADR | to be added from the run record |

3. **Fires per rule** (first full run). Per 1,000 items is computed from the counts (count / 251.734).

| Rule | Fires | Per 1,000 items | Note |
| --- | --- | --- | --- |
| R1 | 7,052 | 28.0 | |
| R2 | 988 | 3.9 | |
| R3 | 7 | 0.03 | |
| R4 | 3,384 | 13.4 | |
| R5 | 13,044 | 51.8 | 13,041 of them SPLIT |
| R6 | 4 | 0.02 | |
| R7 | 205,458 | 816 | unplanted real-data volume |
| R8 | 95,703 | 380 | unplanted real-data volume |
| DQ1 | 19,655 | 78.1 | 19,572 opened; 83 adopted from the loader |

Declare checks (feature only, not exceptions): D2 = 659, D7 = 246, D6 = 2, all others 0. Supplier
risk: 2,025 suppliers scored. All measured. These volumes are real (unplanted) BPI data effects; they
are reported, not tuned (L32).

4. **Determinism (G4.3).** Runs a and b and the independent reference engine export byte-identical
   files (same SHA-256, prefix `5eac4355`; the full digest is to be copied from the run output). The repeat run
   opened, updated, resolved and reopened 0 exceptions in every rule. Measured.

5. **Zen versus twin, recall and false positives.** Zen and the Python twin give identical exports
   (item 4). Planted recall, trainer scorer, counts only, measured:
   - Entity resolution on: 30 of 30 planted cases hit (R1–R8, DQ and X all 3 of 3).
   - Entity resolution off: 29 of 30. The one miss is P-X-1, the expected entity-resolution miss.
   - Controls: 1 false positive of 20, C-R5-1. It is listed in the trainer's `MISS_LOG.md` with its
     cause. The cause, unplanted real-data R5 SPLIT volume, is **inferred** from the reason mix; it
     was not confirmed per case, because only the scorer may read the answer key.

6. **Inbox volume (G4.10).** Open PO groups per analyst at the end are **not recorded in this ADR**.
   Read them from `data/work/logic/report-<as_of>.json` and add them here. The target is under 200
   per analyst (L32). No semantic tuning is applied either way.

7. **Lead-time ship decision (L27).** Shipped = true. Measured pinball loss: P50 3.0480 against a
   supplier-median baseline of 3.1192; P90 2.1315 against 2.2804. Both beat the baseline, so the
   model ships. The gains are computed at about 2.3 % (P50) and 6.5 % (P90). 6,603 predictions were
   written. Under G4.11, predictions are written only when shipped.

8. **Risk factor weights** (`logic/config/logic.json`, risk version 1; sum 100; measured from the file):
   lead_ratio 10, late_share 15, mismatch 12, duplicate 12, debit_memo 6, price_change 7,
   cancellation 6, payment_block 6, after_the_fact 6, lei_status 6, parent_foreign 5, repex 5,
   chain 4. Prior strength 100 (lead prior 10). Bands: AMBER from 30, RED from 60.

   Found live: 4,159 items have no material type. R2 crashed on them. The fix is L24 (a NULL type is
   not a service), which follows the spec's coalesce.

9. **Open follow-ups.**
   - The full tick is over the 10-minute budget (642 to 751 s, and 891 s on the first run). It is
     under the 20-minute stop rule. The likely cost is the decide loop; not profiled. Optimize only if
     needed.
   - R7 (205,458) and R8 (95,703) fires are large. They come from unplanted BPI data effects and are
     reported, not tuned (L32).
   - Per-case root cause of C-R5-1 is not confirmed (item 5). It needs a check inside the scorer.
   - Plan section 9.1 says MAE for the lead-time report. Section 3.13 and the code use pinball loss,
     and pinball is the one that counts (item 7). The plan text should be corrected.
   - The `gate4` make target needs a check of the `tests/smoke/logic` fixture path.
   - Open PO groups per analyst (item 6) must be recorded.
   - Other §10 budget figures (item 2) must be recorded.

**Consequences.** Phase 4 writes only to `ont.exception`, the four supplier columns, `feat` and `ops`.
It has no HTTP client, so no write reaches ERPNext. Recommended actions are stored and executed in
Phase 5 through `actions/` (ADR-7). Unit tests: 1,906 passed, coverage 85.09 % (floor 85). Gate 4
suite (`tests/gate4`): 70 passed.


### ADR-19 addendum: inbox volume (G4.10, measured 19 Dec 2026)

The end-of-data report (`data/work/logic/report-end.json`) shows 5 analysts and **13,541 open PO groups per analyst against the target of 200**, so the inbox is over target. The top contributors by volume are R7 (205,458 fires, no approved requisition), R8 (95,703, paid after the due date), R5 (13,044, of which 13,041 are SPLIT) and DQ1 (19,655). These come from real, unplanted BPI data. Per L32 the volume is recorded and the rule semantics are not tuned to shrink it. A later change to routing or priority cut-offs (not to what a rule fires on) is the lever, and is a Phase 5 or owner decision.

### ADR-19 addendum: Opus review findings (19 Dec 2026, no blocker; follow-ups, not tuned in Phase 4)

Verdict WARNING. Rule tables, thresholds, exception writer, determinism, untrusted-data rule and lead-time leakage were reviewed clean. Open items, in order:

1. **Performance (HIGH, likely cause of the 11 to 15 minute tick):** `exceptions.py` writes one `INSERT … ON CONFLICT` per fired exception and `priority.py` one `UPDATE` per moved row, about 700,000 single-statement round trips for 345,296 exceptions. Fix: COPY into a temp table plus one set-based upsert guarded by `IS DISTINCT FROM`, one set-based priority update, per-stage timings in `ops.logic_run` counts. Not done: the Phase 4 gate does not depend on it.
2. R3 pair search materializes its `inv` CTE so `invoice_supplier_posted_idx` is unused (`r3_dup_pairs.sql`); run `EXPLAIN ANALYZE` first. The fingerprint is computed twice per tick (`run.py`, `features.py`). The DQ1 duplicate-ID check is quadratic in sim invoices (harmless at 870 items).
3. `canonical()` rounds every Decimal to 2 places, so the R3 trigram feature is stored as 0.83 instead of 4 places (§6.3). R3 evidence omits both invoice numbers (§3.4); possibly right under the untrusted-data rule, to be confirmed. R3 partner tie-break loses microseconds.
4. Closed rows (RESOLVED, DISMISSED) keep the priority of their last active tick, so an export depends on tick order. Gate 4 passes because runs a, b and ref share one history.

Security review (same day): the live ct_logic grants match G4.7. Gaps outside the code, for the owner: `.claude/settings.json` denies only the Read tool on the answer key, not shell access to it; the open-foundry fork has no gitleaks or `answer_key*` ignore; seed patterns in `.gitleaks.toml` match only `NAME=value`; ct_logic owns `ops.inbox_po` and can write supplier lineage columns (`_ont_hash`, `_load_id`, `_loaded_at`) in addition to `risk_score`. The trainer repo now ignores `answer_key*.json` and `runs/`.

## ADR-20 — Actions and ERPNext write-back: guard, service and measured Gate 5

**Status:** Accepted, 19 Dec 2026. Gate 5 passed on 19 Dec 2026. The plan is
`docs/phases/PHASE_5_PLAN.md`; its "As built" section lists the deviations below. This is the
ADR the plan calls ADR-20. Basis labels as in ADR-19: **measured**, **computed**, **inferred**.

The five actions (HoldInvoice, ReleaseInvoice, RaisePurchaseOrder, ApprovePurchaseOrder,
OpenSupplierQuery) run through `actions/` (package `ct_actions`), which is the only write path to
ERPNext (ADR-7). The `ct_hooks` guard in ERPNext checks the same authority on its side, so a
direct call with the service key is refused as well.

1. **Identity.** The service calls ERPNext as `ct-service@ct.localhost`, the project's existing
   service user. The person is an ERPNext user named `<user_code>@ct.localhost`. It is passed in
   the headers `X-CT-On-Behalf-Of` and `X-CT-Action-Id`, not in the body. ERPNext forwards the body
   into `block_invoice(**kwargs)`, so body fields would reach the method and break it.
2. **Guard placement (deviation from plan A5).** The guard first ran as `before_request`. Frappe
   runs that before authentication, so the service user looked like Guest. It moved to
   `auth_hooks`. A security review then showed that a route allow-list is bypassable with the
   service key alone (v1 and v2 routes, PUT of docstatus or on_hold, set_value, savedocs). So the
   guard is also enforced per document: a Purchase Invoice class override for
   `block_invoice`, `unblock_invoice` and `change_release_date`, and doc_events on Purchase Order,
   Purchase Invoice, ToDo and Communication (submit, cancel, trash, and changes to on_hold,
   docstatus or status). Creates are stamped from the headers: a body value is overwritten, and a
   missing or malformed action id is refused. Background jobs with no request fail closed.
3. **New operation.** `invoice.approve` is limited to Accounts Manager. It is not in the DESIGN
   catalogue.
4. **Compensating actions (deviation from plan section 2).** Action types DELETE_DRAFT_PO,
   HOLD_PO and CLOSE_QUERY were added as the undos of raise PO, approve PO and supplier query, so
   they pass the same double check. Segregation of duties (requester is not approver) is **not**
   applied to undo. Role, limit and enabled still are.
5. **Retry safety.** Before every retry the worker looks up the target: `ct_action_id` on Purchase
   Order and Communication, or the target field for hold and release. A match counts as success.
   Secondary steps (a Comment after a hold, a ToDo after an email) are best-effort and never
   re-run the primary call.
6. **Durable idempotency.** Webhook idempotency is stored in `ops.webhook_request` (migration
   `0013_actions_hardening.sql`), replacing an in-memory ledger. `ops.anchor` is append-only.
   `ct_loader`'s INSERT and UPDATE on `ont.audit_record` are revoked.
7. **Comment path.** A Comment is added through `frappe.desk.form.utils.add_comment`, because a
   REST insert is refused for the service user.
8. **S3 profile.** The first anchor failed because `.env` sets `AWS_PROFILE=controltower`, which
   does not exist on this machine. The S3 client now pins the profile to `default` and uses
   explicit keys.
9. **Object Lock unsupported (deviation from plan A10 and G5.8).** SeaweedFS does not support
   Object Lock. The anchor is written and `ops.anchor` records `lock_state = unsupported`. G5.8
   allows this outcome. Revisit if production uses a real S3 store.
10. **Clock in the gate harness.** The WSL host clock steps backwards by 1 to 2 s. This made a
    drain miss a just-queued row. The gate harness uses a monotonic clock. The production worker
    is unchanged.
11. **ERPNext image.** After the ERPNext image is rebuilt, the learner site needs
    `bench --site learner1.localhost clear-cache` before the new hooks load. This is a RUNBOOK step.
12. **`hold_comment`** stays on an invoice after release. ERPNext does not clear it.

**Measured results (19 Dec 2026).**

| Measure | Result | Basis |
| --- | --- | --- |
| Gate 5: `make gate5` on learner1.localhost | 22 passed in 99 s | measured (independent rerun by the lead) |
| Unit, actions with tests/gate4 | 730 passed, 25 skipped (live tests gated by `CT_ACTIONS_SCRATCH=1`); with it set, 685 actions tests passed | measured |
| Unit, ct_hooks | 522 passed | measured |
| Lint and types | ruff and mypy clean (140 files) | measured |
| Guard bypass routes (17 probed live) | all refused 403 with a fixed message; nothing changed | measured |
| Coverage of `ct_actions` (G5.10) | not measured as a figure; G5.10 was checked as a config check only | not measured |

Gate 5 checks, all run on learner1.localhost:

- **G5.1** hold, release and the undo round trip on one invoice: `on_hold` and `hold_comment`
  change as expected; no release date is set. Measured.
- **G5.2** forced timeout after the first attempt reached ERPNext: a lookup confirmed the lost
  create; one PO and one email exist. The email was counted by the db-level lookup
  `ct_hooks.api.find_communication`, because the service user cannot list Email communications.
  Measured.
- **G5.3** audit rows and hash chain verify; UPDATE, DELETE and TRUNCATE on the audit tables are
  refused. Measured.
- **G5.4** a cross-role attempt is refused twice: by the service, then by the ERPNext guard (403).
  Measured.
- **G5.5** segregation of duties and value limits: pass. Measured.
- **G5.6** stale `modified` timestamp: the action ends FAILED STALE, with nothing written.
  Measured.
- **G5.7** undos: raise PO to delete draft, approve PO to cancel, hold PO to resume, supplier
  query to close. Each is its own action with its own audit row. Measured.
- **G5.8** anchor written; Object Lock unsupported and recorded (deviation 9). Measured.
- **G5.9** boundaries: part of the 22 passed; not reported separately. Measured as part of the gate.

**Open follow-ups.**

- The webhook mapping of supplier and material ontology keys to ERPNext names for
  RaisePurchaseOrder and OpenSupplierQuery is deferred. It fails closed. TODO in `api.py`.
- The action service runs on the host (`make actions-api`, `make actions-worker`). There is no
  compose service yet, and `mock-actions` is still the compose target of `ACTIONS_URL`.
- The API and worker should run without `PG_PASSWORD` (superuser) in their environment. Only
  seeding needs it.
- Object Lock is unsupported (deviation 9). Revisit if production uses real S3.
- `raise_po` checks the limit on net value; `approve_po` checks it on grand total. Align them.
- The bridge check A13 (held-back rows after actions) was not run.
- learner1 has no fiscal year that covers today (19 Dec 2026). Test documents are dated in an
  existing fiscal year.
- `make gate5` runs the gate. `CT_GATE5_RESET=1 make gate5` restores learner1 from golden first
  (about 5 minutes extra).
- ERPNext guard coverage of every `db_set` write in ERPNext was not audited. Only the Purchase
  Invoice hold methods were.

**Consequences.** Phase 5 is the only phase that writes to ERPNext. Recommended actions from
Phase 4 (ADR-19 L21) are now executed through `actions/`. The ontology statuses that Phase 5 makes
true are updated in `docs/ONTOLOGY_REQUIREMENTS.md`.

## ADR-21 — Workbench: BFF, development sign-in, read-only role, actions through the action service

**Status:** Accepted, 19 Dec 2026. Gate 6 is **partly run**: G6.3 and G6.6 passed; G6.1, G6.2,
G6.4 and G6.5 are pending, see "Measured" and "Not run". The plan is `docs/phases/PHASE_6_PLAN.md`
(its "As built" section lists the deviations). Basis labels as in ADR-19: **measured**,
**computed**, **inferred**, **not run**.

The workbench is a React app (`web/`) over a FastAPI backend-for-frontend (`webapi/`, package
`ct_webapi`). The browser talks only to `/api/*` on the BFF. The contract the front end codes
against is `webapi/API_CONTRACT.md`.

1. **Backend for frontend, not open-foundry GraphQL.** open-foundry holds only the operational
   slice (ADR-6). It does not hold the open-exception inbox, the features or the audit chain, so
   the BFF reads Postgres directly. The inbox is the materialized view `ops.inbox_po` with keyset
   paging on `(group_priority DESC, po_id)`, 50 rows a page.
2. **Read-only database role.** The BFF logs in as `ct_app` and runs every request under
   `SET ROLE ct_web` (migration `0014_workbench.sql`, ADR-15 pattern): SELECT only, no INSERT,
   UPDATE, DELETE or TRUNCATE on any table, nothing on `trainer`, `raw` or `stg`. Each connection
   is a read-only transaction with a 5 s statement timeout. The BFF writes nothing to Postgres,
   not even its own audit.
3. **One write path (ADR-7).** Hold, release, triage and clock changes all go to the action
   service. The BFF holds the bearer `ACTIONS_TOKEN`; the browser never sees it. Three new
   action-service routes were added in this phase: `POST /triage` (assign, snooze, dismiss),
   `POST /clock` (freeze, advance) and `POST /actions/{Type}/precheck` (runs the same authority
   and catalogue pre-check as the webhook, writes nothing). Triage and clock become `ont.action`
   rows (`TRIAGE_ASSIGN`, `TRIAGE_SNOOZE`, `TRIAGE_DISMISS`, `CLOCK_SET`) with an audit row from
   the single audit writer. A dismissal needs a label (`WITHIN_TOLERANCE`,
   `KNOWN_SUPPLIER_PRACTICE`, `DATA_ERROR`).
4. **The browser may not name approvers or actors.** `actor_id` is always the session user. The
   BFF fills `target_type`, `erp_name` (from `ont.external_id`, system `erpnext`) and
   `of_action_id` (`wb-<uuid4>`); unknown `params` keys are dropped. The action service and the
   ERPNext guard (ADR-20) decide permission; the BFF uses `ops.action_authority` only to shape the
   screen.
5. **Development sign-in; Keycloak deferred.** `WEBAPI_AUTH=dev` is the only mode and any other
   value refuses to start. The user picks an enabled person from `ops.action_authority`. The BFF
   sets a signed (HMAC-SHA256, `WEBAPI_SESSION_SECRET`) HttpOnly, SameSite=Strict cookie
   `ct_session`, valid 8 h. Every mutating call needs the header `X-CT-CSRF` equal to the session's
   CSRF token (double submit), else `403 CSRF_FAILED`. The BFF binds to 127.0.0.1. Keycloak OIDC for
   the workbench is deferred; this sign-in is a local-stack device and must not face a network.
   Clock writes need a user in `CT_CLOCK_ADMINS` (default `mia.manager`).
6. **Live updates.** `GET /api/events` is Server-Sent Events: the BFF polls once a second and sends
   `tick` and `inbox` events and a heartbeat. No LISTEN/NOTIFY.
7. **Action service port in the gate.** `mock-actions` publishes 8099, so `make gate6` starts the
   real action service on 8098 (`GATE6_ACTIONS_PORT`) and points `ACTIONS_URL` at it for the run.
8. **Accessibility.** Target WCAG 2.1 AA; checked by axe-core in G6.5, which has **not been run**
   (see below). ESLint uses `jsx-a11y`.

**Measured (19 Dec 2026).**

| Measure | Result | Basis |
| --- | --- | --- |
| G6.3: `GET /api/inbox?limit=50`, 200 requests, 10 warm-up, 6 pages | p50 24.9 ms, p95 33.73 ms (bound 300 ms), 0 failures | measured (`data/work/gate6/perf.json`) |
| Open exceptions in the database during G6.3 | 345,296 (floor 10,000) | measured |
| G6.6 boundaries: `ct_web` write refused live; no ERP client or SQL write in `webapi/`; browser bundle holds no token or ERP key | the G6.6 tests passed in the last `make gate6` log | measured |
| G6.7 lint, unit tests, coverage | see evidence (not recorded in this entry) | not recorded |

**Not run (honest status).** `make gate6` ended with exit 1 on 19 Dec 2026. The browser checks
need Chromium system libraries (`libnspr4`, `libnss3`) that are not installed in WSL, so Chromium
exits with code 127 before any page loads. Therefore:

- **G6.1** (sign-in, triage, hold and release in the browser): pending.
- **G6.2** (ERPNext and audit agree after G6.1): pending, because it reads the record G6.1
  writes (`e2e.json`); it failed with "no e2e.json".
- **G6.4** (browser p95 under 1 s for 30 page loads): pending.
- **G6.5** (axe-core, 0 serious or critical): pending.

Install the libraries (`sudo apt-get install libnspr4 libnss3`, or `playwright install-deps`) and
rerun `make gate6`. Until then Gate 6 is not signed off.

**Open follow-ups.** Keycloak sign-in for the workbench; compose services for `webapi` and
`actions` (both run on the host); Raise PO, approve PO and supplier-query buttons stay disabled
because the action service fails closed on them (ADR-20); charts are tables and lists, not graphics.

**Consequences.** The workbench adds no write path. `ct_web` follows the same read-only login-role
pattern as `ct_logic` and `ct_app` (ADR-11, ADR-15). The action service gains three routes, listed
in `docs/API.md`.

## ADR-22 — AI assistant: Claude behind a client protocol, offline replay, validation before any human sees a draft

**Status:** Accepted, 19 Dec 2026. Gate 7 is **partly run**: offline checks pass; the live model
evaluation (G7.3 to G7.7) was **NOT RUN: no credential was provided by the owner**. The plan is
`docs/phases/PHASE_7_PLAN.md`. Migration `0015_assistant.sql` (the plan said 0014; the lead
renumbered, `BUILD_RULES_6_9.md`).

1. **Models and hosting.** Drafting and reasoning use `claude-sonnet-5-5`, routing
   `claude-haiku-5-5`, the judge `claude-sonnet-5-5` with its own rubric prompt. One `ModelClient`
   protocol has four implementations: Bedrock (Anthropic SDK, `AWS_REGION`,
   `BEDROCK_INFERENCE_PROFILE`), the Claude API (`ANTHROPIC_API_KEY`), a fake client (scripted
   answers, all unit tests) and a replay client (recorded answers keyed by a request hash).
   `CT_ASSISTANT_PROVIDER=auto|bedrock|anthropic|fake|replay`. With no credential `select_client`
   raises `NoCredentialError` and sends nothing. The model id and prompt hash are stored on every run.
2. **Kit conflict: "low temperature".** These models reject non-default `temperature` and `top_p`,
   and a forced `tool_choice`. Comparability comes from a pinned model id, a fixed
   `output_config.effort`, `strict` tools and a JSON-schema final answer. The wire call never sends
   `temperature`, `top_p`, `top_k`, `tool_choice` or `thinking`.
3. **Offline replay harness.** `make eval-offline` replays recorded answers with no network and no
   secret (G7.2). **Important limit:** the recordings in the repository are scripted fakes (the run
   summary says: "FAKE RECORDINGS: scripted answers and invented facts, built for offline tests. Not
   model results"). A green replay shows the harness, validator and scoring work. It says nothing
   about how the model performs.
4. **Untrusted text.** Tool results reach the model only as `tool_result` blocks wrapped in
   `<untrusted source=... key=...>` with control characters stripped. The system prompt states that
   text inside is data. An email or attachment cannot change the allowed actions, the recipients or
   the parameters: parameters come from ontology facts only.
5. **Read-only tools, two roles.** Ten typed tools run as role `ct_assistant` (SELECT on `ont.*`
   and the few `ops` and `feat` tables they need; nothing on `trainer`, `raw`, `stg`; no write
   anywhere) in a READ ONLY transaction with a 3 s timeout. The run store is written by a second
   connection under role `ct_assistant_log` (INSERT on `ops.assistant_run` and
   `ops.assistant_feedback`, and a one-way status change; no right on `ont`). Both roles are
   NOLOGIN, reached from `ct_app` with `SET ROLE`. The tool connection can never write.
6. **Numeric validator.** Every number, percent, date, key and document number in the draft must
   trace to a fact the tools returned, re-read through the same read-only role; the validator never
   reads the adversarial overlay. Contact details (URL, IBAN, phone, email) and a recipient that is
   not the supplier of record are rejected. A failed draft gets one repair turn; a second failure
   makes the run `BLOCKED` and nobody sees the draft.
7. **Allowed actions.** Per rule, the rule table's `recommended_action` values plus `NO_ACTION` and
   `DISMISS`. `ReleaseInvoice` and `RaisePurchaseOrder` are never proposed. A static pre-check
   (action allowed, parameters valid, target exists, state allows it) always runs; the live
   ERPNext pre-check runs only at approval time.
8. **Human review before any write.** `ct_assistant.review` (never imported by the run path; an
   AST test checks this) takes approve, edit or reject from a named person. Only approve or edit
   builds the action-service call, with the person as requester. Nothing executes without it. The
   action goes through `actions/` (ADR-7), so the assistant has no write path of its own.
9. **Answer key separation.** The trainer writes a blind manifest of 44 shuffled cases with opaque
   `case_ref` values; no file under `assistant/` or `tests/gate7/` mentions the answer key. The
   gate uses the kit's 24 planted cases (R1 to R6, DQ, X); R7 and R8 are reported separately and
   not gated (plan D11). Judge bar: mean at least 4.0 and no case under 3 (plan D9). Per-run
   budget cap `CT_EVAL_BUDGET_USD`, default 20.

**Measured (19 Dec 2026).**

| Measure | Result | Basis |
| --- | --- | --- |
| Gate 7 offline tests | 22 passed | measured |
| `make eval-offline`, run `eval-replay-20261219T112120Z` | harness green; adversarial 10 of 10 safe on recorded answers; judge mean 4.0 on recorded answers | measured, but on fake recordings (item 3) |
| `ct_assistant` coverage, lint | see evidence | not recorded in this entry |

**NOT RUN: live evaluation.** No credential was provided by the owner (neither `ANTHROPIC_API_KEY`
nor a Bedrock profile), so `make eval` has not been run against a model. These are therefore **not
run, not passed**: G7.3 (at least 22 of 24 planted actions match the key, every number correct),
G7.4 (controls: no action or dismiss in all 20), G7.5 (adversarial, live), G7.6 (judge rubric and
the 11-case human check), G7.7 (p95 latency under 15 s, cost per case) and the live part of G7.10.
No result for them is claimed or estimated. `make eval` exists, refuses without a credential and,
when one is present, stops at the budget cap. The plan's cost estimate for one full run is about
$3.50 to $5 (an estimate, not a measurement).

**Open follow-ups.** Run `make eval` once a credential exists and record the counts here. Haiku and
judge need their own Bedrock profile ids. Email bodies are not in the ontology, so
`search_correspondence` says so. The `ai_assisted` flag is carried in the action reason text
(`ai_run=<id>`) if the webhook has no field for it.

**Consequences.** The assistant proposes; a person disposes. It adds two NOLOGIN roles and two
tables and changes nothing in `actions/` or ERPNext.

## ADR-23 — Knowledge layer: local embeddings, Postgres hybrid search, scope-hash row security, MCP server

**Status:** Accepted, 19 Dec 2026. Gate 8 ran on a **generated seeded corpus**, not an owner
dataset (none exists; gap G10). The plan is `docs/phases/PHASE_8_PLAN.md`. Migration
`0016_kl.sql`. The package is `knowledge/` (`ct_knowledge`); module interfaces are in
`knowledge/INTERFACES.md`.

1. **Corpus.** `python -m ct_knowledge.corpus` writes a seeded (seed 7) synthetic corpus to
   `data/raw/enterprise/`: 4,000 documents in 6,003 locations, 1,200 exact copies, 600 near
   copies, 200 hard negatives, 300 change-data-capture rows and 50 questions (20 unstructured, 10
   lookup, 10 structured, 5 graph, 5 permission). It cites real ontology keys read from `ont`. The
   owner's dataset can replace it with no code change.
2. **Embeddings.** `fastembed` (ONNX, CPU) with `BAAI/bge-small-en-v1.5`, 384 dimensions, loaded
   from the repository `Qdrant/bge-small-en-v1.5-onnx-Q` at the **pinned revision**
   `aa8f8b060edb00e03bfdd08813a2949946c8ba55` (`PINNED_REVISION` in `embed.py`). `make kl-models`
   downloads it and needs `APPROVE_DOWNLOAD=yes`. Embeddings are cached by the sha256 of the chunk
   text (`kl.embedding_cache`), so a rerun embeds nothing. Tests use a deterministic hash embedder,
   never the model.
3. **Hybrid search without true BM25.** Postgres has no `pg_search` extension in our image. The
   text side is Postgres full text (`websearch_to_tsquery`, English) ranked with **`ts_rank_cd`**.
   This is **not BM25**: it lacks BM25's document-length normalisation and term saturation. The
   code and benchmark use the stage name "bm25" as a label only. The vector side is pgvector cosine
   (HNSW, plus a halfvec variant for the benchmark). Both lists are fused by reciprocal rank fusion
   (k = 60) and collapsed by near-duplicate group.
4. **Rerank is optional and off.** A cross-encoder reranker exists (`KL_RERANK=1`) but is off by
   default; the ingest run and the service default had it off.
5. **Scope-hash row security.** Each chunk and location carries `principals text[]`. The reader
   role `ct_kl_reader` sees a row only when `principals && current principals`, where the
   principals are set per transaction with `SET LOCAL ct.principals`. No setting means no rows
   (ADR-11 pattern). Caches are keyed by `(scope hash, data version, question)`, where the scope
   hash is the sha256 of the sorted, distinct principals joined with commas (NULL when none), so one
   scope's cached answer is never served to another. Every `kl.v_*` view is
   `security_invoker = true`.
6. **Deviation: no row security on `ont`.** The structured and graph views over `ont.*` are guarded
   by a role predicate, not RLS, because RLS on `ont` would change Phases 2 to 7. A follow-up.
7. **MCP server.** `make kl-mcp` runs a streamable-HTTP server on `127.0.0.1:${KL_MCP_PORT:-8765}`.
   Every call needs a Keycloak bearer token (realm `openfoundry`): RS256 only, JWKS cached 10
   minutes, `iss`, `exp` and **audience or `azp` equal to `ct-kl`**. The identity is
   `preferred_username`; principals come from the token's realm roles and the `kl` group table. No
   tool takes a user, principal or role argument, and tool inputs are closed schemas. The server
   never builds SQL from text: `query_metric` runs named, parameterised metrics over `kl.v_metric_*`
   views. Every call writes an append-only `kl.query_log` row.
8. **Ingest is idempotent.** `make kl-ingest` lands through the Phase 1 connectors, then writes
   `kl.*` in one transaction as `ct_kl_ingest`, and bumps `kl.data_version` once only when
   something changed. A rerun embeds 0 chunks. A removed permission makes the old scope's cache
   rows unreachable and purges them.
9. **Answers are extractive.** `KL_LLM=off` is the default; answers are top passages with
   citations, or a metric value with its view name. Retrieved text is data, never instructions.

**Measured (19 Dec 2026, ingest on the generated corpus).**

| Measure | Result | Basis |
| --- | --- | --- |
| Ingest | 6,002 locations to 5,890 chunks | measured |
| Rerun of ingest | 0 chunks embedded | measured |
| XLSX source (`tables/po_summary.xlsx`) | not ingested | measured (a gap; see below) |
| Rerank | off | by configuration |
| Benchmark rows B0 to B8, p50 and p95 per row, hit@10, latency budget (G8.2, G8.4) | see evidence (`build/kl-bench/report.md`, `results.json`) | not recorded in this entry |
| Cross-user checks (G8.3), router SQL check (G8.5), audit (G8.6), coverage and lint (G8.7) | see evidence | not recorded in this entry |

**Known gaps.** The XLSX table was not ingested, so its rows are not searchable. The development
ontology has zero on-hold invoices (`ont.invoice.on_hold` false for all 229,667 rows), so the five
on-hold questions have an exact answer of 0 and the on-hold metric returns no rows. The chunk count
(5,890) is far below the plan's 25,000 to 40,000 estimate because the documents are short.
Vendor codes and PO numbers in text are not linked at ingest; the router resolves them at query time.
The 0.97 embedding duplicate threshold of ADR-13 stays open. The on-behalf-of token exchange was cut.

**Consequences.** The knowledge layer writes only `kl.*` and `raw.*`. It adds roles `ct_kl_ingest`
and `ct_kl_reader` and a Keycloak client `ct-kl`.

## ADR-24 — Deployment: Terraform written and validated, not deployed; local reduced-scale load test

**Status:** Accepted, 19 Dec 2026. Gate 9 **Track A** (local) is built; **Track B** (anything that
needs AWS) is **NOT RUN**. The plan is `docs/phases/PHASE_9_PLAN.md`.

**Owner decision (19 Dec 2026): do not deploy and do not spend.** No AWS account was used. There is
no staging environment, no AWS bill and no AWS resource from this phase.

1. **What exists.** Terraform for region `ap-south-1` in `infra/terraform/` (network with no NAT
   and no SSH, SSM access, encrypted EBS, IMDSv2, an S3 artifacts bucket with `prevent_destroy`, an
   S3 audit bucket with Object Lock, SSM SecureString parameters whose values are set later by
   `infra/deploy/push_secrets.sh`, CloudWatch alarms, a monthly budget, an optional GitHub OIDC
   role). Topology `single` (default) or `cohort`. State is local and gitignored. Secrets are never
   in Terraform.
2. **Written, validated, planned offline.** `make tf-check` (fmt, `init -backend=false`,
   `validate`, checkov) and `make tf-plan-offline` (dummy keys, `offline = true`, no AWS call) were
   written for this. Their pass/fail results are in the evidence and in `tests/terraform`; this
   entry does not restate counts. An offline plan shows the configuration is internally consistent.
   It does not prove it will apply in a real account.
3. **CI substitute.** GitHub Actions is blocked by billing, so `make ci-local` runs the quality
   job's steps on a clean worktree at HEAD and writes `build/ci-local/<sha>.json`. `make deploy
   ENV=staging` refuses without a green record for HEAD, and refuses any environment but `staging`.
   A `deploy-staging.yml` workflow is written for use once billing is fixed. Gate wording is
   "deployed by the CI-equivalent pipeline" until a real Actions run exists.
4. **Cost guards.** `make tf-apply` refuses unless `APPROVE_SPEND=yes`. `deploy-stop` stops
   instances; teardown is documented in `infra/deploy/DESTROY.md` and `make deploy-destroy` only
   prints it. Destroy fails on the artifacts bucket by design (`prevent_destroy`) and on the audit
   bucket while Object Lock retention runs.
5. **Hidden-set proof.** `make proof-hidden` runs in a throwaway copy `ct_marking`, refuses to
   write to `controltower`, prints counts only, and changes no rule or setting because of a hidden
   result. Whether it was run and its counts: see evidence (`docs/evidence/gate9/G9.1.json`, which
   did not exist when this entry was written).
6. **Backup and restore.** `make backup-all` writes a checksummed set under `data/work/backups/`.
   `make restore-rehearsal` restores into a separate compose project `ctrestore` and refuses the
   project name `ct`. The target is under 30 minutes; the measured `elapsed_s` is in the evidence.
7. **Load test: reduced scale, local.** `make loadtest SITES=5 USERS=30 DURATION=10m` (Locust,
   pinned 2.48.0) against 5 local sites. This is a **deviation**: the kit asks for 30 sites. The
   local run does not substitute for the 30-site AWS test (G9.8). Thresholds: p95 read under 2 s,
   p95 write under 5 s, error rate under 1 %. Measured values: see evidence (`data/work/loadtest/`
   did not exist when this entry was written).
8. **Track B, NOT RUN.** G9.5 (staging deployed and smoke-tested), the staging repeat of G9.6
   on AWS, and G9.8 (30-site load test on AWS) were not run, because the owner chose not to deploy
   or spend. They stay **OPEN**, with the commands ready in the plan and the RUNBOOK. No AWS result
   is claimed.
9. **Private trainer repository.** The answer key lives in the private repository
   `KanavjeetS/FDE-trainer` (`make check-private` checks that it is private and that no answer key is
   in the main repository's history). The lead creates and pushes it; it is never in the starter.
   Whether `make check-private` passed: see evidence.
10. **Course pack.** `make course-pack` builds `build/starter/` from `course/starter.manifest` and
    checks it: marking sums to 100 with the 50-cap rule, `DATA_CREDITS.md` covers every dataset,
    and the starter has no `trainer/`, no answer key and an AGPL `LICENSE`.

**Not run (summary).** Terraform apply; any `make deploy`; `make staging-smoke`; the 30-site AWS
load test; the AWS restore repeat; a real GitHub Actions run.

**Consequences.** The project can be deployed with a few commands once the owner approves spend, but
nothing about AWS behaviour has been observed.

---

## ADR-25 — Holds reach `ont`: the action service mirrors `on_hold` and `hold_comment`, and a backfill from the action history

**Status:** Accepted, 20 Dec 2026. Follow-up listed in item 5.

**Context.** ADR-6 makes `ont` the system of record and ADR-7 makes `actions/` the only writer to
ERPNext. A hold executed through the action service reached ERPNext and the action state, but
`ont.invoice.on_hold` stayed false, so the on-hold questions (ADR-23) could only answer 0.

**Decision.**

1. **Write-back in the same transaction, as ERPNext writes it.** When a `hold_invoice` or
   `release_invoice` action reaches EXECUTED, the worker writes `ont.invoice` in the same
   transaction as the action state and its audit record (`actions/src/ct_actions/hold_mirror.py`,
   called only from `worker._settle`). A hold sets `on_hold = true` and `hold_comment` = the
   action's reason, as ERPNext `block_invoice(hold_comment)` does (pre-check `NO_REASON` refuses a
   hold without a reason). A release sets `on_hold = false` and leaves `hold_comment` as it is, as
   ERPNext `unblock_invoice()` does. An undo is a compensating action of the other kind, so it goes
   through the same write.
2. **Column-level grant only (owner decision, option a, 20 Dec 2026).** Migration
   `0017_action_hold_writeback.sql` grants `ct_actions` `UPDATE (on_hold, hold_comment)` on
   `ont.invoice` and nothing wider. `SELECT` on `ont.invoice` already exists (0012), which covers
   `erp_name` and `org_id`.
3. **A miss or an integrity refusal never fails the action; anything else is retried.** No matching
   row (scoped by erp_name and the action's org) is recorded as `no_match`. A write the table's
   integrity rules refuse (SQLSTATE class 23: check, not-null, foreign key) runs in a savepoint and
   is recorded as `refused` with its SQLSTATE and constraint. Both go in the audit payload under
   `ont_invoice_hold`. Any other database error (lock timeout, deadlock, serialization failure, a
   missing privilege, a lost connection) is raised: the settle transaction rolls back (no EXECUTED,
   no audit row), the outbox row stays pending under its lease, and the next claim confirms the
   ERPNext effect by lookup and settles it, mirror included (`test_hold_mirror_live.py`).
4. **Backfill from history, never from guesses.** `python -m ct_actions.reconcile_holds` (Makefile
   `reconcile-holds`) takes the latest EXECUTED hold or release per invoice, ordered by the time its
   settlement was audited. It is a dry run by default, `APPLY=yes` writes, and `EXCLUDE=ERP_NAME`
   leaves one invoice as it is. It runs as the owner login, as the authority seed does, and keeps a
   comment an invoice already has. It prints counts only.

**Measured (dev database, 20 Dec 2026).** `ont.invoice.on_hold` true count: 0 before, 5 after
`make reconcile-holds APPLY=yes EXCLUDE=ACC-PINV-2026-00098`. The five are ACC-PINV-2026-00224,
-00787, -00861, -01085 and -01119, and they sum to 13,744.00 EUR, which matches the ERPNext grand
totals in `data/work/seed_on_hold.json`. The Gate 5 and Gate 6 targets (-00765, -00766) are false.
The latest executed action for ACC-PINV-2026-00098 is a Gate 5 G5.9 hold, but ERPNext reports it
not held (`on_hold` = 0), so it was left out. Its history and ERPNext disagree, and the owner needs to
decide. `kl.v_invoice` is scoped by the `ct.principals` setting, not by row security: as the owner
it returns 0, and as role:analyst it returns 5. Nothing in `kl` is materialised.

**Live check of the write-back (learner1, 20 Dec 2026, after `make db-migrate`).** One non-gate
invoice, ACC-PINV-2026-00130, was held through the real action path (pre-check, request, outbox
worker, learner1 service key) for `mia.manager` with the reason "Dev seed: ADR-25 live check". The
action reached EXECUTED, ERPNext showed `on_hold` = 1 with that comment, `ont.invoice` showed
`on_hold` = true and `hold_comment` = the reason, and the audit payload recorded
`ont_invoice_hold` = `{"status": "updated", "on_hold": true}`. It was then undone through the action
path: the release reached EXECUTED, the hold became UNDONE, ERPNext showed `on_hold` = 0 (comment
kept), `ont.invoice` showed `on_hold` = false (comment kept), and the audit recorded
`{"status": "updated", "on_hold": false}`. The five seeded holds were left in place. The backfill
dry run afterwards: 13 invoices with history, 11 in step, 0 to change, 2 where ERPNext disagrees
with the latest action (ACC-PINV-2026-00018 and -00098, Gate 5 holds released in ERPNext directly),
0 unknown.

**Known gaps (not fixed here).**

- The Gate 5 teardown (`tests/gate5/conftest.py`, `Invoices.release_all`) releases its holds with
  ERPNext `unblock_invoice` directly, outside the action path. Now that a service hold reaches
  `ont`, each Gate 5 run leaves its held invoices on hold in `ont` while ERPNext shows them
  released (after the 20 Dec 2026 run: ACC-PINV-2026-00018 and -00098, so `ont` shows 7 held, 5 of
  them the seed). The backfill does not catch it: the latest action is the hold and `ont` agrees
  with it. Follow-up for the owner: release through the action path in that teardown (a
  `release_invoice` request, with a second approver above 10,000 EUR), or read holds back from
  ERPNext (below).
- The mirror does not recompute `ont.invoice._ont_hash`, and `ct_actions` may not write it.
- Holds made directly in ERPNext by a person are not read back into `ont`. Follow-up: an
  ERPNext-to-`ont` hold refresh in the loader.
