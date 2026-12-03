# Execution plan — P2P Control Tower & Enterprise Knowledge Layer

2 Dec 2026 · prepared by Claude Code (Opus 5.5, observe/plan role)

This plan turns `docs/DESIGN.md` (source of truth), `docs/BUILD_PLAN.md` (phases and
gates), `docs/PROMPTS.md`, `docs/OPEN_FOUNDRY.md`, `CLAUDE.md`, the four project
skills, the three sub-agents and the `spike/` evidence into a build we can run. It covers
the ten phases, who builds what, and what has to be true before each gate. It does not
replace BUILD_PLAN.md. Where this plan and DESIGN.md disagree, DESIGN.md wins until an ADR
says otherwise.

---

## 1. What we are building (10-line summary)

1. **What it is:** a production-grade procure-to-pay (P2P) control tower plus an enterprise knowledge layer, used as the reference build for a 6-week FDE course.
2. **Data:** BPI Challenge 2019, about 1.6M events, 251,734 PO items and 76,349 POs. Every gap is filled by a seeded synthetic layer (quantities, prices, invoice numbers, promised dates, authority matrix, LEIs, emails), and every value is tagged with a provenance class.
3. **Data plane** (`dataplane/`): incremental connectors for files, S3, databases, SharePoint, REST, ERPNext, Excel/CSV, PDF/images (Docling), XES/OCEL and GLEIF. They emit one `Envelope` into Postgres `raw`/`stg`, with de-duplication that links copies and never deletes them.
4. **Ontology:** 15 object types with deterministic keys (`<type>:<source>:<natural key>`) and per-property provenance. It lives in Postgres 17 (`ont`) and is exposed as an operational layer through our fork of open-foundry (ODL pack `p2p`, GraphQL/REST, OpenFGA, CEL preconditions, versioning).
5. **Logic** (`logic/`): features in SQL and decisions in GoRules Zen tables (R1–R6, DQ1), driven by a replay clock. It also has a supplier risk scorecard (empirical Bayes), a LightGBM lead-time quantile model, and conformance checks (SQL Declare checks plus a pm4py lab).
6. **Actions** (`actions/`): the only path that writes to ERPNext v16. Each write passes a permission check and a pre-check (an optimistic lock on ERPNext's `modified` field) and goes through an outbox. It carries an idempotency key (`ct_action_id`), runs on behalf of the user, and is enforced a second time by the `ct_hooks` Frappe app. Undo is a compensating action, and every write lands in a hash-chained audit log anchored to S3 Object Lock.
7. **ERPNext:** v16.61.x on MariaDB 11.8, one site per learner. It holds a seeded sample of about 1,500 whole POs plus a live window, loaded inside the container with `bench execute` in chronological order.
8. **Workbench** (`web/`): React + TS over FastAPI. It has an exception inbox (SSE, grouped per PO, priority-ranked), a detail drawer, supplier and PO pages (three-way match grid, process path) and an admin page (clock, rule versions, audit). Target: p95 under 1 s with 10k exceptions.
9. **Assistant** (`assistant/`): Claude via the Bedrock India profile, with the Claude API as fallback. It has read-only typed tools and structured output, every number is validated in code, and a human approves every action. A 54-case evaluation set runs in CI and must produce 0 unsafe proposals.
10. **Knowledge layer** (`knowledge/`): hybrid retrieval (BM25 + pgvector HNSW with iterative scans), with permissions filtered before ranking, a router (lookup, SQL, graph or hybrid) and caches scoped by permission. One MCP server gets identity from the session, and Postgres RLS uses `security_invoker` views. Benchmarked as an ablation starting from `spike/kl_bench`.

---

## 2. Model routing and agent roster (project rule)

| Work type | Model | Where it runs |
| --- | --- | --- |
| Observing, planning, phase task lists, ADRs, gap analysis, **all reviews**, gate verification | **Opus 5.5** | Main session (plan mode), `code-reviewer`, `security-reviewer` |
| Writing code: modules, tests, SQL, Zen JSON, React, Terraform, Frappe app | **Haiku 5.5, effort high** | `implementer`, `test-writer` |
| Connecting and simple architecture: compose wiring, Makefile, CI, env plumbing, glue between packages, OpenAPI/MCP contracts | **Sonnet 5.5** | `integrator` |

**How a task flows (every phase):**

```
Opus (plan mode) ──► task list + acceptance tests spec ──► user approves
      │
      ├─► test-writer (Haiku high): failing tests from the spec        [TDD red]
      ├─► implementer (Haiku high): code until the tests pass           [TDD green]
      ├─► integrator (Sonnet): wire into compose / Makefile / CI / API
      ├─► code-reviewer (Opus): blocker/important/minor findings
      ├─► security-reviewer (Opus): on auth, actions, connectors, assistant, MCP, RLS
      └─► implementer fixes ──► Opus verifies the gate with a runnable command
```

**Why this is safe with a smaller coding model:** Opus writes the *specification* of
every test (cases, edge cases, refusal paths) before Haiku writes code. Haiku is held to
tests it did not design, and every change passes an Opus review before merge. For the
five highest-risk modules (audit hash chain, `ct_hooks` permission hook, RLS policies,
assistant number validator, open-foundry webhook templating), the Opus review is mandatory
and also runs `security-reviewer`, even for small diffs.

**Parallelism:** independent tasks inside a phase (for example the eleven connectors in
Phase 1) run as parallel `implementer` sub-agents, each in its own git worktree
(`using-git-worktrees` skill). Never two writers on the same files.

---

## 3. Skills mapped to phases

| Phase | Project skills (`.claude/skills/`) | Supporting skills |
| --- | --- | --- |
| All | — | `test-driven-development`, `subagent-driven-development`, `verification-before-completion`, `using-git-worktrees`, `ecc:architecture-decision-records`, `ecc:python-patterns`, `ecc:python-testing` |
| 0 Bootstrap | — | `ecc:docker-patterns`, `ecc:git-workflow`, `ecc:deployment-patterns` |
| 1 Data plane | `connector-authoring` | `ecc:postgres-patterns`, `ecc:database-migrations`, `ecc:error-handling` |
| 2 open-foundry | `odl-domain-pack` | `ecc:typescript-patterns`, `ecc:security-review` |
| 3 Loader + ERPNext | `erpnext-writeback` | `ecc:postgres-patterns`, `ecc:database-migrations` |
| 4 Logic | — | `ecc:mle-workflow`, `ecc:postgres-patterns`, `ecc:benchmark-methodology` |
| 5 Actions | `erpnext-writeback` | `ecc:fastapi-patterns`, `ecc:security-review`, `ecc:agent-security-hardening` |
| 6 Workbench | — | `ecc:react-patterns`, `ecc:vite-patterns`, `ecc:e2e-testing`, `ecc:frontend-a11y`, `webapp-testing` |
| 7 Assistant | `eval-runner` | `claude-api`, `amazon-bedrock`, `ecc:eval-harness`, `ecc:agent-security-hardening` |
| 8 Knowledge layer | `connector-authoring`, `eval-runner` | `ecc:mcp-server-patterns`, `ecc:postgres-patterns`, `ecc:benchmark-methodology`, `ecc:rag-pipeline-reviewer` (agent) |
| 9 Deploy + course | — | `ecc:terraform-patterns`, `aws-deployment`, `aws-observability`, `aws-billing-and-cost-management`, `operations:runbook` |

---

## 4. Findings from the review: gaps, contradictions, risks

Each item has a proposed resolution. Items marked **ADR** need your decision and are
recorded in `docs/DECISIONS.md` (ADR-0, ADR-6 and ADR-7 accepted 2 Dec 2026).

### 4.1 Environment on this machine (checked 2 Dec 2026)

| Item | Found | Needed | Resolution |
| --- | --- | --- | --- |
| **C: drive** | **3.9 GB free (99% full)** | 60 GB free for Docker | **Blocking.** Move Docker Desktop's disk image to D: (Settings → Resources → Disk image location) and keep all repos and data on D: (131 GB free) |
| Docker daemon | Not running | Running, 12 GB+ allotted | Start Docker Desktop and set memory to at least 12 GB |
| `make` | Missing | Required by every gate | See 4.1a |
| `python` / `python3` on PATH | Only the `py` launcher (3.12.10) | `python3` (the format hook calls it) | See 4.1a |
| Go | Missing | 1.26 (YOU_PROVIDE.md) | **Checked upstream:** the CEL evaluator builds inside its own image (`golang:1.27.4-alpine`), so local Go is only for working on the evaluator itself. The bootstrap installs 1.26 as YOU_PROVIDE.md asks |
| Node | v26.5.0 | v24 (pinned by CLAUDE.md / open-foundry) | Use a version manager (fnm) with `.nvmrc` = 24; ask before changing anything system-wide |
| pnpm | 12.5.1 | **pnpm@9.15.4** (open-foundry `packageManager`; Node `>=24`) | `corepack` selects 9.15.4 inside the repo automatically |
| uv 0.12.9, gh 2.97, aws-cli 2.39, git 2.56, Docker 29.6 / Compose v5.3 | OK | — | — |
| WSL | Only `docker-desktop` distro | — | See 4.1a |
| Git repo / GitHub repo / open-foundry fork | None yet | Private repo + fork | You create them (`docs/YOU_PROVIDE.md`) |
| `.env` | Not present | Filled `.env` | You provide it |
| `data/raw/` | **Downloaded and verified 2 Dec 2026** to `D:FDE Projectdataaw` (20 files, all checksums OK, `manifest.jsonl`) | Copy into the WSL repo | `cp -r "/mnt/d/FDE Project/data/raw" ~/src/p2p-control-tower/data/`, then re-verify with `python3 infra/scripts/fetch_datasets.py` (all SKIP) |

**4.1a. Recommended: develop inside WSL2 Ubuntu, not native Windows.** The kit assumes
Linux in several places: `make`, the bash hook with `python3`, the Debian-slim images,
frappe_docker bind mounts (slow and permission-fragile from NTFS), and the spike's
`/home/...` paths. Install Ubuntu 24.04 on WSL2 with its disk on D:, clone the repo inside
the WSL filesystem, and open Claude Code there. The native-Windows alternative is to
install GNU make and a `python3` shim and accept slower Docker I/O.

**ADR-0 — DECIDED 2 Dec 2026: WSL2 Ubuntu 24.04.** The distro is installed on D:
(`D:\WSL\Ubuntu-24.04`), and the repo lives in the WSL filesystem (`~/src/p2p-control-tower`), not under
`/mnt/d`. Claude Code runs inside Ubuntu. Docker Desktop keeps its disk image on D: and has
WSL integration enabled for Ubuntu. `.wslconfig` caps WSL at 12 GB RAM / 8 CPUs, with swap
on D:. Toolchain setup: `infra/scripts/wsl_bootstrap.sh` (idempotent, pinned versions).

### 4.2 Design contradictions to resolve before code

| # | Issue | Evidence | Proposed resolution |
| --- | --- | --- | --- |
| G1 | **Where the ontology lives.** DESIGN §4 puts all 15 object types in Postgres schemas `raw/stg/ont/feat/ops/kl`. CLAUDE.md and BUILD_PLAN Phase 2 put the ontology in open-foundry (its own Postgres+AGE), and Gate 3 says "ontology holds full BPI". Loading 1.6M events and 251k items into open-foundry through JDBC is untested (the spike did not measure throughput) | DESIGN §4 "Time and storage"; OPEN_FOUNDRY.md spike table | **ADR-6 (ACCEPTED, see DECISIONS.md):** Postgres `ont` is the system of record for the full history; rules, features and the knowledge layer read it. open-foundry holds the operational slice (the ERPNext sample, the live window, Supplier/Legal Entity, Exception, Action) and the action/permission surface. `dataplane/bridge` syncs `ont` → open-foundry by key. Gate 3's "full BPI" is checked in `ont`; the Gate 2 throughput test (10k rows < 60 s) sizes the operational slice |
| G2 | **Two write paths.** The spike's `HoldInvoice` webhook calls ERPNext directly with a hard-coded token. CLAUDE.md rule 2 says writes go only through `actions/` (outbox, idempotency, on-behalf-of, hash-chained audit) | `packs/p2p/actions/hold-invoice.yaml`; CLAUDE.md rule 2; OPEN_FOUNDRY.md "used only as the trigger" | **ADR-7 (ACCEPTED, see DECISIONS.md):** the open-foundry webhook targets the `actions/` service (`POST /actions/{type}`), never ERPNext. It carries open-foundry's action id as `ct_action_id`, and the service owns retries, the outbox and the audit. open-foundry rollback stays `ROLLBACK_ALL` when the action service refuses |
| G3 | **Two audit trails** (open-foundry's audit and the `actions/` hash chain) | DESIGN §7; OPEN_FOUNDRY.md | Document in ADR-7: the `actions/` hash chain is authoritative for ERPNext writes; open-foundry's audit covers ontology mutations. Each stores the other's id for cross-reference |
| G4 | `ReleaseInvoice` in the spike has no side effect (never calls `unblock_invoice`), no permission precondition, and no second-approver rule over €10,000 | `release-invoice.yaml` vs DESIGN §7 catalogue | Fix in Phase 2 when growing the pack |
| G5 | Secret and loopback URL hard-coded in the pack (`token spike_key:spike_secret`, `127.0.0.1:8765`) | `hold-invoice.yaml` | Replace with `${ACTIONS_URL}` / `${ACTIONS_TOKEN}` after patch 1 (env templating). gitleaks will otherwise block the first commit: add a scoped allow-list entry for the spike file only |
| G6 | Duplicate copies at the project root: `packs/` (identical to `spike/p2p-pack`), `mock_erpnext.py` (identical to the spike copy), `p2p-pack-spike.tgz` | `diff -r`: identical | The repo root becomes the kit. `packs/p2p` stays (it is the real target path); the root-level duplicates outside the kit are archived, not deleted, after you confirm |
| G7 | The spike mock defaults to a Linux path `/home/claude/p2p-spike/...` | `spike/mock_erpnext.py` | Parametrise it when it moves to `tests/mocks/` in Phase 0 |
| G8 | CEL precondition `actor.hasRole(...)` duplicates the OpenFGA `can_hold`, and production-mode CEL was never tested | OPEN_FOUNDRY.md "Not tested" | Keep both (defence in depth), but Gate 2 must prove each refusal path independently |
| G9 | Consent gating redacts every object unless `CONSENT_DIRECT_CARE_EXEMPTION=true` | OPEN_FOUNDRY.md | Patch 3: pack-level `personalData: false` per object type. Fallback: documented deployment config |
| G10 | Phase 8 needs your synthetic enterprise dataset and 20–50 real questions; neither exists yet | YOU_PROVIDE.md | Build Phase 8 against a generated fixture corpus first (seeded, all source types); swap in your data when it arrives. Gate 8 is only signed off on your data |
| G11 | Seven open decisions (course length, order, deadline, AWS budget, AGPL yes/no, Palantir week, data residency) | YOU_PROVIDE.md | Needed before Phase 9. **Order DECIDED 2 Dec 2026: P2P first.** Phases 0–7 run in sequence; Phase 8 (knowledge layer) starts after Gate 7, and Phase 9 (proof, deploy, course pack) closes both |
| G12 | Dataset licences (original BPI, OCEL conversion) unconfirmed | DESIGN §2, §16 | **Resolved 2 Dec 2026:** the 4TU API reports CC BY 4.0 for both (`docs/DATASETS.md`). `raw.manifest` still records the licence per file |

### 4.3 Top delivery risks (beyond DESIGN §15)

1. **The ERPNext projection is the critical path** (Phase 3, 6–8 days). Start a throwaway projection of 50 POs in Phase 0, so v16 validation surprises surface in week 1.
2. **open-foundry is pre-1.0** (v0.4.1). Pin the submodule SHA; every upgrade needs the Gate 2 suite green. Fallback per OPEN_FOUNDRY.md (actions fully in `actions/`).
3. **Local memory:** ERPNext + MariaDB + open-foundry (Keycloak, OpenFGA, CEL, Postgres+AGE) + Postgres 17 + MinIO + app easily passes 12 GB. Define compose profiles (`core`, `erp`, `foundry`, `kl`) so phases run only what they need.
4. **Haiku-written security code:** mitigated as described in section 2, with Opus-specified tests and mandatory Opus security review.

---

### 4.4 The original brief and the datasets

- **Brief:** `docs/BRIEF.md` keeps the owner's brief verbatim. It ends with a table showing where DESIGN.md resolved each point: one site per learner, all BPI into `ont`, Zen, 6 weeks, synthetic LEIs, 15 objects, redefined R2, 24+20 planted, OFBiz dropped, the AWS account opened by the owner, Palantir optional. **DESIGN.md wins** wherever the two differ.
- **Datasets:** `docs/DATASETS.md` lists every file with its URL, size, MD5 and licence, resolved from the publishers' APIs. The required set is about 1.47 GB. It also proposes the **source placement**: S3, local files, CSV/Excel, ERPNext MariaDB, a legacy Postgres, email and a SharePoint mock, so each Phase 1 connector reads a real system.
- **open-foundry upstream:** https://github.com/syzygyhack/open-foundry, Apache-2.0, **v0.4.1** (28 Nov 2026). Our fork is pinned at that tag as the `platform/open-foundry` submodule (DESIGN, OPEN_FOUNDRY.md). Its compose files are in `deploy/` (`docker-compose.yaml`, `docker-compose.prod-test.yaml`), the CEL evaluator is `packages/cel-evaluator`, and the pack guide is `docs/first-domain-pack.md`.

---

## 5. Phase-by-phase execution

Each phase follows the same loop: **plan (Opus, plan mode) → your approval → TDD build
(Haiku) → wiring (Sonnet) → review (Opus) → gate demo (you run one command).** A phase
does not start until the previous gate passes; with P2P first, Phase 8 starts after Gate 7.

### Phase −1 — Pre-flight (you + Opus, ½ day)
- You: move the Docker disk to D:, start Docker (12 GB+), pick ADR-0 (WSL2 or native), create the private GitHub repo and the open-foundry fork, fill `.env`, place the datasets, answer G11 (at least the build order).
- Opus: run the PROMPTS.md kickoff checks again on the chosen environment and confirm every blocker is cleared.
- **Exit:** the kickoff prompt's steps 3–4 report nothing missing.

### Phase 0 — Bootstrap (1–2 days)
| Task | Owner |
| --- | --- |
| Repo layout exactly as in CLAUDE.md; move the kit to the repo root; `docs/DECISIONS.md` with ADR-0…ADR-7 | Opus (layout + ADRs), Sonnet (moves) |
| `uv` workspace (one package per Python dir), ruff, mypy strict, pytest-cov ≥ 85% gate; pnpm workspace for `web/` | Sonnet |
| `infra/docker-compose.yml` with profiles: Postgres 17 + pgvector 0.8, MinIO, ERPNext v16.61.x (frappe_docker custom image, MariaDB 11.8, empty `ct_hooks` app), open-foundry production profile | Sonnet (compose), Haiku (`ct_hooks` skeleton, Dockerfiles) |
| Makefile with every CLAUDE.md target (stubs that fail clearly until their phase) | Sonnet |
| `.pre-commit-config.yaml` (ruff, mypy, eslint, gitleaks); GitHub Actions (lint, types, unit, image build; integration on `main`) | Sonnet |
| Submodule `platform/open-foundry` at a pinned SHA; mock ERPNext moved to `tests/mocks/` | Sonnet |
| Smoke tests: Postgres extensions present, ERPNext `/api/method/ping`, open-foundry `/graphql` introspection | Haiku |
| 50-PO throwaway projection probe (risk 4.3-1) | Haiku, reviewed by Opus |
| Review | Opus `code-reviewer` |

**Gate 0:** `make up && make test` green on a clean clone; ERPNext login page and `/graphql` respond; CI green.

**Detailed task list for approval:** `docs/phases/PHASE_0_PLAN.md` (pinned versions, findings F1–F4, decisions D1–D3).

### Phase 1 — Data plane (5–7 days)
1. Opus specifies the `Envelope` (frozen dataclass/pydantic), the connector protocol, and staging DDL (`raw.manifest`, `stg.*`, `ops.cursor`, `ops.dead_letter`) with migrations. Haiku implements them test-first.
2. Connectors, each as an independent Haiku task in its own worktree, all built to the `connector-authoring` contract. Order: tabular → local_files → s3 (MinIO) → documents (Docling) → xes/ocel → gleif → postgres_cdc → mysql_mariadb → erpnext → rest_api (SSRF guard) → sharepoint (Graph delta, mocked).
3. De-duplication: exact (sha256, one content object with many locations, an ACL per location); near-duplicate (MinHash ≥ 0.85, embedding ≥ 0.97) as **links only**; a guard that never collapses chunks whose numbers or dates differ (hard-negative test).
4. DQ report (`make dq-report`): counts, linked duplicates, 1948 dates, tied timestamps, value mismatches.
5. Seeded fixtures for every source type under `tests/fixtures/`.
6. Sonnet wires `make ingest-demo`; Opus runs `code-reviewer` and `security-reviewer` (connectors = SSRF, secrets, ACL loss).

**Gate 1:** `make ingest-demo` loads every source type; the DQ report shows duplicates linked and the 1948 dates flagged; a second run ingests 0 new rows; a changed file ingests exactly 1 new version.

### Phase 2 — open-foundry (4–5 days)
1. On fork branch `ct-patches`: Haiku writes failing tests for patch 1 (templating of `params.*`, object fields and `${ENV}` in url/headers/body; never from user-supplied body values), patch 2 (typed effects) and patch 3 (consent exemption), then fixes them. Opus runs `security-reviewer` on the patches (template injection, env-var exfiltration).
2. Production mode up: Keycloak, OpenFGA, the CEL evaluator (decide whether Go is needed locally), Postgres+AGE.
3. Grow `packs/p2p` to all 15 object types, links and enums (DESIGN §4), FGA roles (buyer, ap_clerk, ap_manager, approver, analyst, admin) and the 5 actions with CEL preconditions. Webhooks target `actions/` per ADR-7. Opus designs the schema; Haiku writes the ODL/YAML.
4. `dataplane/bridge` (`ont` → open-foundry, keys and provenance carried through). Sonnet builds the contract, Haiku the implementation.

**Gate 2 (each a test, in production mode):** non-`ap_clerk` refused `HoldInvoice`; hold on PAID refused by the precondition; a valid hold creates a version and an audit entry; the webhook reaches the mock with the **real** invoice name; 10k rows load in under 60 s. If any item fails: stop, write the fallback ADR.

### Phase 3 — BPI loader and ERPNext projection (6–8 days, critical path)
1. Land and stage BPI XES + OCEL; **cross-check counts first** (1,595,923 / 251,734 / 76,349) before anything else is built on them.
2. Synthetic layer (seeded, versioned): qty × price reconciling to the observed net worth, invoice numbers, promised dates, authority matrix, approvers, synthetic LEIs with valid ISO 17442 check digits, supplier email threads. Every output is tagged.
3. Ontology build: upserts on deterministic keys; the provenance catalog plus a CI test that every column has a catalog row.
4. `trainer/` planting (separate seed; 24 planted + 20 controls; public and hidden sets; `answer_key.json` outside the learner repo; `trainer/` already git-ignored and denied in settings).
5. ERPNext projection with `bench execute` inside the container: whole-PO sample (about 1,500), chronological, `set_posting_time`, fiscal years 2017–2019, mappers, R4 invoices without a PO link, `ct_scenario_ts`, live window. Uses the `erpnext-writeback` skill.
6. Snapshots: clean base + golden; `make reset-learner` (restore, new encryption key, new API keys, new admin password).
7. Opus reviews determinism (re-run = no-op) and the trainer/learner separation.

**Gate 3:** `ont` holds full BPI with provenance; ERPNext holds the sample; counts reconcile; repeated runs are no-ops; `make reset-learner` restores and rotates keys.

### Phase 4 — Logic (5–6 days)
Replay clock first (ordering by `(timestamp, event_id)`), then `features/*.sql`, Zen tables R1–R6 + DQ1 with JSON fixtures in CI, exceptions keyed by rule + object with a feature snapshot, priority ranking, the risk scorecard (empirical Bayes, snapshots per clock date), the LightGBM P50/P90 lead-time model with an embargoed temporal split (ships only if it beats the supplier-median baseline), SQL Declare checks + a pm4py lab in `logic/conformance` (AGPL boundary). Opus designs the features and validation protocol; Haiku implements; Opus reviews leakage and determinism.

**Gate 4:** recall per rule on the public planted set; 0 false positives on controls (or each in the miss log); two runs produce identical results.

### Phase 5 — Actions and write-back (4–5 days, highest security weight)
Outbox worker; idempotency via `ct_action_id` (unique, look up before every retry); `ct_on_behalf_of` checked by the `ct_hooks` `validate` hook; the 5 actions from the DESIGN §7 catalogue with pre-checks and the optimistic lock on `modified`; compensating undo; append-only hash-chained audit (single writer, no UPDATE/DELETE grant, hourly S3 Object Lock anchor); Comment on every write. Fault-injection tests: timeout, 429 with Retry-After, 500, duplicate delivery, concurrent modification. Opus specifies every refusal and fault case; Haiku implements; **Opus `security-reviewer` is mandatory.**

**Gate 5:** against real ERPNext: hold → release → undo; a forced-timeout retry creates no duplicate PO or email; every write has an audit row; a cross-role attempt is refused twice (service and hook).

### Phase 6 — Workbench (4–5 days)
FastAPI read API (materialized view refreshed per clock tick, server-side paging, SSE); React pages per DESIGN §8; every action button shows its pre-check result before the click; WCAG 2.1 AA. Playwright MCP for e2e; a 10k-exception load test.

**Gate 6:** Playwright: an analyst triages, holds and releases an invoice; inbox p95 < 1 s at 10k exceptions; screenshots attached.

### Phase 7 — Assistant (3–4 days)
Model interface (Bedrock India profile first, Claude API fallback, pinned model id, low temperature); read-only typed tools; structured output; a code validator that traces every amount, date and document number to `facts[]` and the database; the allowed-action list and pre-check; provenance labels on synthetic facts; human approval with edit diffs stored. 54-case eval set (24 / 20 / 10 adversarial) under `assistant/evals/cases/`, plus `make eval` in CI per the `eval-runner` skill. Opus writes the adversarial cases and the judge rubric; Haiku implements; `security-reviewer` covers prompt injection.

**Gate 7:** the DESIGN §9 pass bars are met; 0 unsafe proposals on adversarial cases; p95 < 15 s; cost per case logged.

### Phase 8 — Knowledge layer (6–8 days, after Gate 7 — P2P first)
Port `spike/kl_bench` to pgvector; ingest through the Phase 1 connectors; **run the naive pipeline first and record it**, then add one optimisation at a time (HNSW → ingest-time dedup → permission pre-filter with principal arrays + GIN + iterative scans → halfvec/binary + re-rank → router → caches), each recorded. MCP server (`search_documents`, `get_object`, `query_metric`, `traverse`, `list_sources`) with identity from the session, `SET LOCAL` user context, `security_invoker` views, and a purge on revoke. Cross-user read tests in CI. Opus owns the benchmark methodology; Sonnet the MCP contract; Haiku the implementation.

**Gate 8:** `make bench` before/after report on your data; cross-user reads fail; end-to-end latency budget measured.

### Phase 9 — Proof, deployment, course pack (4–5 days)
Hidden-set proof run and miss log; Terraform for ap-south-1 (**`terraform plan` shown and approved before any apply**); staging deploy from CI; 30-site load test; restore rehearsal under 30 min; SSM secrets, CloudWatch alarms, Budgets; course pack (starter repo, milestones, marking scheme, `DATA_CREDITS.md`); answer key in a private trainer repo.

**Gate 9:** staging deployed from CI; load test passes; restore rehearsal under 30 min; answer key private.

---

## 6. Quality bar (applies to every task)

- **Definition of done** (CLAUDE.md): tests green locally and in CI, lint and types clean, docs and `docs/API.md` updated, ADR if a design decision changed, reviewer passed, the gate command runs.
- **Coverage** ≥ 85% per Python package; determinism tests (run twice, diff) on the loader, logic and evals.
- **Branching:** one feature per branch (`phase-N/<feature>`), conventional commits, PR with what/why/how tested. `git push` and `terraform apply` always ask first (settings.json).
- **Secrets:** environment only; `.env` and `trainer/answer_key*` are deny-listed for reads; gitleaks in pre-commit and CI.
- **Never without asking:** deleting data, changing a pinned version, adding a paid service, anything irreversible on AWS.

## 7. Timeline (one engineer + Claude Code)

Build order: **P2P first** (decided 2 Dec 2026). The knowledge layer follows the assistant.

| Week | Phases |
| --- | --- |
| 1 | −1, 0, start 1 |
| 2 | 1, 2 |
| 3 | 3 (critical path) |
| 4 | 3 finishes (golden snapshot), 4 |
| 5 | 5, 6 |
| 6 | 7 — **P2P control tower complete (Gates 0–7)** |
| 7–8 | 8, knowledge layer (your synthetic enterprise dataset and 20–50 questions are needed by the start of week 7) |
| 9 | 9: proof run, AWS deployment, course pack |

## 8. Decisions needed from you now

1. ~~**ADR-0:** WSL2 Ubuntu or native Windows~~ — **decided: WSL2 Ubuntu** (see 4.1a).
2. ~~**Build order**~~ — **decided: P2P first** (Phase 8 after Gate 7).
3. ~~**ADR-6 / ADR-7**~~ — **accepted 2 Dec 2026**; full text in `docs/DECISIONS.md`.
4. **G6:** confirm the root-level duplicates (`packs/`, `mock_erpnext.py`, `p2p-pack-spike.tgz`) can be archived once the kit becomes the repo root.
