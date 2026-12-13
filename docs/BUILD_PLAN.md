# Build plan — phases, deliverables, gates

Ten phases. Each ends with a **gate**: a demo the user runs with one command. Do not
start a phase until the previous gate passes (Phase 8 may run in parallel from Phase 2).
Estimated effort assumes one engineer working with Claude Code; the design doc's
6-week reference build covers Phases 0–7 and 9.

| Phase | Name | Est. | Depends on |
| --- | --- | --- | --- |
| 0 | Bootstrap: repo, CI, Docker stack | 1–2 days | — |
| 1 | Data plane: connectors, envelope, staging, de-dup, parsing | 5–7 days | 0 |
| 2 | open-foundry: fork, patches, production mode, `p2p` pack, bridge | 4–5 days | 0 (1 for the bridge) |
| 3 | BPI loader, synthetic layer, planted errors, ERPNext projection | 6–8 days | 1, 2 |
| 4 | Logic: features, Zen rules, risk score, lead-time model, conformance | 5–6 days | 3 |
| 5 | Actions and ERPNext write-back | 4–5 days | 2, 3 |
| 6 | Workbench | 4–5 days | 4, 5 |
| 7 | AI assistant and evaluation set | 3–4 days | 4, 5 |
| 8 | Knowledge-layer service + MCP server + benchmark | 6–8 days | 1, 2 (parallel track) |
| 9 | Proof run, AWS deployment, course pack | 4–5 days | all |

---

## Phase 0 — Bootstrap

**Build**
- Repo layout from `CLAUDE.md`; `uv` workspace for Python packages; pnpm for web.
- Fork `syzygyhack/open-foundry` to the user's GitHub; add it as submodule `platform/open-foundry`.
- `infra/docker-compose.yml`: Postgres 17 + pgvector, ERPNext v16.61 (frappe_docker, MariaDB 11.8, custom image with app `ct_hooks`), open-foundry stack (its own compose, production profile), MinIO as local S3.
- Makefile with every command in `CLAUDE.md`. `.pre-commit-config.yaml` (ruff, mypy, eslint, gitleaks).
- GitHub Actions: lint, type check, unit tests, build images; integration tests on `main`.

**Gate 0:** `make up && make test` green on a clean clone; ERPNext login page and open-foundry `/graphql` both respond; CI green.

## Phase 1 — Data plane (the "data sources" layer)

**Build** (`dataplane/`)
- `envelope.py`: the one record format every connector emits: `source_system, source_uri, source_version (etag), content_hash (sha256), mime_type, modified_at, acl_principals[], payload | blob_ref, ingested_at, load_id`.
- Connector interface (`discover`, `read_incremental(cursor)`, `checkpoint`), cursor state table, retries with backoff, dead-letter table.
- Connectors, each with fixture tests:
  - `postgres_cdc` (logical replication / watermark fallback), `mysql_mariadb` (watermark; reads ERPNext DB read-only)
  - `s3` (bucket listing + SQS event mode; MinIO locally)
  - `local_files` (folder watcher → S3 landing)
  - `sharepoint` (Microsoft Graph driveItem delta + permissions; mocked in CI, live test behind a flag)
  - `rest_api` (generic, paginated) and `erpnext` (Frappe REST, `modified` watermark)
  - `tabular` (Excel/CSV → typed tables, schema inference, column profiles)
  - `documents` (PDF, DOCX, PPTX, images → Docling → text + tables + layout JSON)
  - `ocel` and `xes` (event logs) and `gleif` (golden copy CSV + deltas)
- Staging in Postgres schemas `raw` and `stg`; `raw.manifest` records every file/source with hash and licence.
- De-duplication: exact (content hash, many locations per content object, each with its own ACL); near-duplicate links (MinHash for text, embedding ≥ 0.97 for chunks) that **link, never delete**; never collapse chunks whose numbers or dates differ.
- Data-quality report generator (`make dq-report`).

**Gate 1:** `make ingest-demo` loads one sample of every source type (the user supplies fixtures or uses generated ones) into `stg`; the DQ report shows counts, duplicates linked, and the BPI 1948 dates flagged; re-running ingests 0 new rows.

## Phase 2 — open-foundry integration

**Build**
- In the fork, branch `ct-patches`, each with tests (see `docs/OPEN_FOUNDRY.md`):
  1. Webhook side effects: resolve `body` values and URL placeholders from action params and target object fields (`invoice.erpName`, `params.reason`, `${ENV}`).
  2. Effects: keep booleans and numbers typed (today `true` becomes `"true"`).
  3. Consent: configuration so non-personal object types are not consent-gated (or document the exemption setting).
- Run its stack in **production mode** (OIDC via its Keycloak, OpenFGA, CEL evaluator sidecar, Postgres+AGE).
- `packs/p2p`: grow `spike/p2p-pack` into the full ontology from `docs/DESIGN.md` §4 (15 object types, links, enums), permissions model (roles: buyer, ap_clerk, ap_manager, approver, analyst, admin), and the 5 actions from §7 with CEL preconditions.
- `dataplane/bridge`: maps `stg` tables to open-foundry objects through its JDBC connector + field mappings (or its GraphQL bulk API if faster). Provenance columns carried through.

**Gate 2:** in production mode, a user without `ap_clerk` is refused `HoldInvoice`; holding a PAID invoice is refused by the precondition; a valid hold creates a version and an audit entry; the webhook reaches the `actions/` endpoint (a contract mock in Phase 2; the ERPNext leg is tested in Gate 5) with the **real** invoice name; 10,000 rows from `ont` load into objects in under 60 seconds, timed end to end with `make bridge` (the Phase 2 fixture: 10,301 objects, 17,288 links and 10,300 organisation tuples). Reworded by ADR-16 (D3, ADR-7, ADR-6).

## Phase 3 — BPI loader and ERPNext projection

**Build** (`loader/`, following `docs/DESIGN.md` §5)
- Land and stage BPI 2019 (original XES) and the OCEL conversion; cross-check counts (1,595,923 events; 251,734 items; 76,349 POs).
- Synthetic layer (seeded, versioned): quantities and unit prices, supplier invoice numbers, promised dates, authority matrix and approvers, synthetic LEIs from GLEIF structure, supplier email threads.
- Planting (trainer-only, separate seed): 24 planted errors + 20 near-miss controls; public set and hidden set; `answer_key.json` never in the learner repo.
- ERPNext projection: run inside the ERPNext backend container (`bench execute`), whole-PO sample (~1,500 POs), chronological, `set_posting_time`, fiscal years, mappers for PO → receipt → invoice, live window, `ct_scenario_ts` custom field; backups: clean base + golden reference.

**Gate 3:** ontology holds full BPI with provenance; ERPNext holds the sample; counts reconcile; repeated runs are no-ops; `make reset-learner` restores and rotates keys.

## Phase 4 — Logic

**Build** (`logic/`, §6): replay clock; `features/*.sql`; Zen tables R1–R6 + DQ1 with JSON fixtures; exceptions keyed by rule + object; priority ranking; supplier risk scorecard with empirical-Bayes smoothing; LightGBM lead-time quantile model with embargoed temporal split; SQL Declare-style checks + pm4py lab.

**Gate 4:** public planted set: recall reported per rule; 0 false positives on controls (or each listed in the miss log); deterministic results across two runs.

## Phase 5 — Actions and ERPNext write-back

**Build** (`actions/` + `erpnext/ct_hooks`, §7): outbox worker; service user per site + `ct_on_behalf_of` checked by a Frappe hook; `ct_action_id` unique fields; hold/release invoice (no release date), raise/approve PO, supplier query; compensating undo; append-only hash-chained audit with S3 Object Lock anchoring.

**Gate 5:** end-to-end against real ERPNext: hold → release → undo; retry after a forced timeout creates no duplicate PO or email; every write has an audit row; a cross-role attempt is refused twice (service and ERPNext hook).

## Phase 6 — Workbench

**Build** (`web/`, §8): inbox with SSE updates, exception drawer, supplier page, PO page with three-way match grid and process path, admin (clock, rule versions, audit viewer). Accessible (WCAG 2.1 AA).

**Gate 6:** Playwright e2e: an analyst triages, holds and releases an invoice; p95 inbox load < 1 s with 10,000 exceptions.

## Phase 7 — AI assistant

**Build** (`assistant/`, §9): read-only typed tools, structured output, code validation of every number, human approval, Bedrock India profile with Claude API fallback; evaluation set of 54 cases (24 planted, 20 controls, 10 adversarial) run by `make eval` in CI.

**Gate 7:** pass bars from §9 met; 0 unsafe proposals on adversarial cases.

## Phase 8 — Knowledge-layer service (parallel track)

**Build** (`knowledge/`, §11): start from `spike/kl_bench`; ingest the user's synthetic enterprise data through the Phase 1 connectors; hybrid retrieval (BM25 + pgvector + permission filters with iterative scans), router (lookup / SQL / graph / hybrid), caches keyed by permission scope and data version; MCP server with identity from the authenticated session and Postgres RLS (`security_invoker` views); benchmark runs the naive pipeline first, then one optimisation at a time.

**Gate 8:** `make bench` produces the before/after report on the user's data; cross-user read attempts fail; end-to-end latency budget measured.

## Phase 9 — Proof, deployment, course pack

**Build:** hidden-set proof run and miss log; Terraform for AWS Mumbai (EC2 m7i.xlarge for ERPNext, app host, S3, SSM, CloudWatch alarms, Budgets); restore runbook rehearsed; load test of 30 learner sites; course pack (starter repo, milestones, marking scheme, `DATA_CREDITS.md`).

**Gate 9:** staging deployed from CI; load test passes; restore rehearsal under 30 minutes; trainer answer key in a private repo.
