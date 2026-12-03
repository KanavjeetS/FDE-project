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
| ADR-10 | Resolutions of the prompt-versus-docs gaps for the data-sources layer | Gaps 1–4 accepted; 5–13 proposed | 3 Dec 2026 |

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
ADR-8, pinned fork). Gaps 5–13 are proposed and stay open until the owner confirms them.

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
| 5 | Four provenance classes | Add the fifth class `planted` (trainer only, DESIGN §4); CI checks every column against `ont.property` | Proposed |
| 6 | Link chunks at embedding similarity ≥ 0.97 | Link only, never collapse. Add a numbers-and-dates signature check before any link, because 0.97 alone merged 1,982 of 2,000 hard negatives (DESIGN §11) | Proposed |
| 7 | Gate 0 needs CI green with open-foundry `/graphql` | ADR-9: CI runs `core` and `erp`; open-foundry checks run locally and go in the PR | Proposed |
| 8 | Makefile targets `ingest-demo dq-report bridge reset` | Add as stubs that say which phase builds them; keep `reset-db` and `reset-learner` | Proposed |
| 9 | "Write the code yourself" | `CLAUDE.md` model routing: Opus plans and reviews, Haiku codes, Sonnet wires, reviews are separate | Proposed |
| 10 | One `phase-N` branch per phase | `CLAUDE.md`: one feature per branch, one PR per phase built from feature branches | Proposed |
| 11 | `postgres_cdc` via logical replication | Add `wal_level=logical` when the CDC connector lands (Phase 4); watermark fallback first | Proposed |
| 12 | `make env` sets up `.env` | `make env` adds keys missing from an existing `.env`, clears comments that leaked into values, and never overwrites a real value | Implemented in Phase 0 |
| 13 | Target layout | `CLAUDE.md` layout, plus `dataplane/quality/` and `dataplane/cli.py` | Proposed |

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

