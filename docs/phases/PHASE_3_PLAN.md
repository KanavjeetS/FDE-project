# Phase 3 — BPI loader, synthetic layer, planting and ERPNext projection: task list for approval

**Status: APPROVED by the owner on 13 Dec 2026** ("Approve all": D1–D14 as recommended,
including publishing fork patches 4b and 7, the pin move, removing the fixture rows from
open-foundry and creating the private `ct-trainer` repo). The D9 tolerance stays open until task
3.14; test data must work with both. Written by Opus on 13 Dec 2026 from the
kit (`p2p-control-tower-kit`: DESIGN §4, §5, §6, §10, §14; BUILD_PLAN Phase 3; EXECUTION_PLAN
Phase 3; the `erpnext-writeback` and `odl-domain-pack` skills), this repo's BUILD_PLAN (Gate 3),
`docs/ONTOLOGY_REQUIREMENTS.md` (binding), ADR-6, ADR-8, ADR-10, ADR-14, ADR-16, RUNBOOK (probe
and peak memory) and a read of the code on branch `phase-3` (`43be7aa`). Fork pin: `v0.4.1-ct.2`
(`30e1e96`).

## Prerequisites

| Item | State on 13 Dec 2026 (how checked) |
| --- | --- |
| Gate 2 passes | Done, 56 of 56 (ADR-16, RUNBOOK "open-foundry") |
| Raw datasets on disk | **Already downloaded on 2 Dec 2026**, MD5 equal to the publisher's (`data/raw/manifest.jsonl`, `verified: true`): BPI XES 728,558,522 bytes, BPIC19.zip 68,251,991 bytes (extracted `BPIC19.jsonocel`, 1,526,253,626 bytes), GLEIF L1/RR/repex zips (513/24.6/63.2 MB, publish of 2 Dec 2026), `ocel_sim/02_p2p.xml`. Phase 3 needs **no new download** (D1) |
| Disk | **The real limit is D: with 52.8 GB free.** Both virtual disks live there: WSL (`ext4.vhdx`, 16.5 GB) and Docker (`docker_data.vhdx`, 56.9 GB). The 941 GB that `df` shows inside WSL is only the virtual disk's maximum size. `data/raw` uses 2.8 GB. Docker: 27.7 GB images, 3.5 GB volumes, 22 GB build cache (13.5 GB reclaimable, `docker system df`). Vhdx files grow and do not shrink by themselves. C: 33 GB free |
| RAM | WSL VM 11 GiB + 4 GiB swap, 8 CPUs (`free -h`, `nproc`, `.wslconfig` memory=12GB). With core + foundry running now: 3.5 GiB used, 8.2 GiB available; the 17 running containers use about 2.6 GiB (`docker stats --no-stream`). The full stack at idle (all profiles) was 2.8 GiB (RUNBOOK task 0.14). Not measured yet: ERPNext under a bulk load, Postgres during the 1.6M-event COPY (task 3.1 measures both) |
| ERPNext | Image `ct-erpnext:v16.61.0` built; `erp` profile currently down. Probe (RUNBOOK task 0.13) stopped at master data: no `Transit` warehouse type, no `All Supplier Groups` on a fresh v16 site |
| Fork | `toOntologySchema()` returns `version: 1` always (`packages/api/src/schema-loader.ts:797`); the bulk route has no delete and a many-to-one re-target returns 409 (ADR-16 known limits) |
| open-foundry contents | The Phase 2 fixture (10,301 objects, `_src_system = 'fixture'`) is loaded in tenant `ct` |

## Scope

BUILD_PLAN Phase 3 and DESIGN §5 steps 1–7, plus ONTOLOGY_REQUIREMENTS §1 step 4 and §6 (the
simulated P2P log). Phase 3 fills `ont` with the full BPI history (ADR-6), bridges only the
operational slice to open-foundry, and projects a sample into ERPNext. Rules, features and the
replay clock are Phase 4; `actions/` is Phase 5.

## What exists vs what is missing

| Area | Exists (path) | Missing for Phase 3 |
| --- | --- | --- |
| Land | `infra/scripts/fetch_datasets.py` (+ test), `data/raw/manifest.jsonl`; `raw.manifest` table (`0002_dataplane.sql`) | Copy of the JSONL manifest rows into `raw.manifest` with SHA-256 and licence for every file Phase 3 reads |
| Stage | `dataplane/connectors/xes_ocel.py` parses XES/OCEL into a JSON payload in `stg.content`; `dq.py` flags 1948 dates | **Typed `stg` tables** (`stg.bpi_event`, `stg.bpi_case`, `stg.ocel_object`, `stg.ocel_event`, `stg.ocel_e2o`, `stg.sim_*`). **Streaming parsers**: `_xes` uses `ET.fromstring` on the whole file and `_ocel` uses `json.loads`, which cannot hold a 728 MB XES or a 1.5 GB JSON-OCEL in 11 GiB; the file connector also caps reads at 256 MiB (RUNBOOK). `ts_quality` per event (pre_2018, future, tied) |
| Ontology tables | `0006_ont.sql`: 15 types + organization, `ont.event_object`, `ont.external_id`, unique `(_src_system, _src_record_id)`; `0001_ont_property.sql` catalog with the `planted` class | The **ontology builder** (stg → ont upserts on deterministic keys, row hash, no-op re-run); catalog rows for every BPI column; links derived from shared events (ONTOLOGY_REQUIREMENTS §1 step 4) |
| Synthetic layer | Nothing (`loader/src/ct_loader/__init__.py` is empty; `make seed` is a stub) | Seeded, versioned generators: qty × price, invoice numbers, promised dates, authority matrix, approvers, synthetic LEIs, vendor→LEI, email threads |
| Planting | `trainer/` git-ignored; `.claude/settings.json` denies reading `trainer/answer_key*.json` | Everything: trainer schema, planter, public and hidden sets, answer key, separation checks |
| Bridge | `dataplane/bridge/*` (reader, mapper, batcher, FGA, reconcile, `ontHash`, hold-back) | **Slice filters** (ADR-6); delete and re-target handling (needs patch 4b); fixture removal |
| Pack | 15 types + Organization, links incl. `RequisitionBecomes`, ontology-doc properties (rating, paymentTerms, priority, department, condition, paymentMethod, costCenter), RuleId R1–R8 + DQ1 | Any schema change is blocked by the version-1 bug; `srcRecordId @unique` (D6) |
| ERPNext | `ct_hooks` app (empty hooks); `loader/probe/probe_50.py` (throwaway); create-site job | Master-data bootstrap (company, warehouse types, supplier groups, UOM, items, fiscal years 2017–2019), custom fields `ct_scenario_ts` and `ct_action_id`, projection module, user mapping, `creation` back-fill, repost drain, two backups, `make reset-learner` |
| Make targets | `seed`, `reset-learner` are stubs that exit 1 | `make land stage synth plant build-ont project snapshot seed reset-learner gate3` |

## Gate 3 (testable, with numbers)

Each line is a test in `tests/gate3/` (names contain `gate3`; the ERPNext and foundry ones are
skipped in CI under ADR-9 and run by `make gate3`).

| # | Check | Passes when |
| --- | --- | --- |
| G3.1 | Staged BPI counts | `stg.bpi_event` = **1,595,923** rows; distinct cases = **251,734**; distinct `(Company, Purchasing Document)` = **76,349** |
| G3.2 | OCEL cross-check | Event count and per-activity counts of `BPIC19.jsonocel` equal the XES; every OCEL item object maps to one XES case; differences listed in the DQ report (target 0 unexplained) |
| G3.3 | Ontology holds full BPI (ADR-6) | `ont.process_event` = 1,595,923; `ont.po_item` = 251,734; `ont.purchase_order` = 76,349; `ont.employee` = distinct BPI users (627 expected, 20 `batch_*` with `is_system_actor`); `ont.supplier` = distinct vendors (1,961–1,975 expected; exact count recorded); every event has ≥ 1 `ont.event_object` row |
| G3.4 | Dirt kept | Events dated before 2018 (the 1948 rows) and after 2019 are in `ont.process_event` unchanged, with `ts_quality` set; count equals `stg` |
| G3.5 | Provenance | Every `ont` column (except technical columns) has exactly one `ont.property` row; every row has non-null `_src_system`, `_src_record_id`, `_load_id`, `_loaded_at`; `packs/p2p/provenance.yaml` matches the catalog |
| G3.6 | Synthetic reconciles | For every item, `quantity × unit_price_eur` = observed `net_value_eur` within €0.01; every synthetic LEI passes the ISO 17442 mod-97 check and is **absent** from GLEIF L1; every synthetic column is classed `synthetic` or `assigned_for_teaching` |
| G3.7 | Simulated P2P log (ONTOLOGY_REQUIREMENTS §5, §6) | 4,493 objects and 8,300 events loaded; 870 orders: **803 OK, 67 HOLD**; PO3411 OK, supplier Supplier14; exercise 1 (77 mismatch events on 77 orders, 8 overlap with the 67; 30 orders with two invoices; 41 reused invoice IDs, 44 held orders touch one), exercise 2 (0 late; 900 payment links 16–33 days early), exercise 4 (A 20/223, B 43/388, C 34/289) answered by SQL over `ont`; reused invoice IDs keyed per (invoice, order) with a DQ1 row each |
| G3.8 | Deterministic re-run | A second run of land, stage, synth, build-ont and bridge reports 0 inserts, 0 updates, 0 deletes; generator output hashes equal across two runs with the same seed |
| G3.9 | Slice in open-foundry | Reconciliation clean: open-foundry holds exactly the slice (sample POs and their items, receipts, invoices, payments; all suppliers, legal entities, employees); 0 fixture rows left; second bridge run = 0 changes |
| G3.10 | ERPNext holds the sample | Submitted POs = sample size (target 1,500 ± 0, about 5,000 items); receipts and invoices per PO equal the sample manifest; sum of PO grand totals equals `ont` within €0.01; R4 invoices have no PO link and `po_required = No`; 0 postings outside FY 2017–2019; every document has `ct_scenario_ts`; live window (after the cutover) has open POs and unpaid invoices (count > 0 each, numbers recorded); `ont.external_id` has one row per projected document |
| G3.11 | ERPNext re-run | A second projection run creates 0 documents |
| G3.12 | Planting separation | Public set 24 planted + 20 controls (or the D8 count) present in the learner data; `git ls-files` in both repos contains no `answer_key*`, no planting seed and no `trainer/` path; `ct_app` cannot read schema `trainer`; a planted value's catalog class equals the property's class (DESIGN §4) |
| G3.13 | Snapshots | Clean-base and golden backups exist with SHA-256 recorded; Repost Item Valuation queue = 0 before each |
| G3.14 | `make reset-learner SITE=learner1.localhost` | Restores from the golden backup in < 10 min; afterwards `encryption_key` differs from golden, every API key is new (an old key gets 401), the Administrator password changed; no secret printed |

Also `make lint`, `make test-py` (coverage ≥ 85% on `ct_loader`) and `make smoke` green.

## Decisions for the owner

| # | Decision | Recommendation | Alternative |
| --- | --- | --- | --- |
| D1 | Dataset downloads | **None needed.** Use the files landed on 2 Dec 2026: BPI 2019 XES (4TU, DOI 10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1, 728.6 MB, CC BY 4.0), BPI 2019 OCEL (4TU, DOI 10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1, 68.3 MB zip, CC BY 4.0), GLEIF Golden Copy L1/RR/repex (goldencopy.gleif.org, 600.8 MB, CC0), simulated P2P OCEL (Zenodo 13879980, CC BY 4.0). Sizes, MD5 and licences were verified against the publishers' APIs on 2 Dec (DATASETS.md, manifest); not re-checked on the web today | Refresh GLEIF to the newest publish (about 600 MB; changes the synthetic-LEI collision check input, not needed) |
| D2 | Disk and RAM: how the stack runs during the heavy steps | Disk: task 3.1 also measures growth per step; stop if D: would drop below 15 GB (ask before pruning the Docker build cache, which deletes data). RAM: stage and build-ont with **core only**; project to ERPNext with **core + erp, foundry down**; bridge with core + foundry. Peak measured in task 3.1; stop if a step goes above 9 GiB | Everything up at once (2.8 GiB idle, but the load peaks are unmeasured; Phase 2 risk says the three profiles together can pass 12 GB) |
| D3 | Parsing the 1.5 GB JSON-OCEL | Add `ijson` (BSD, pure-Python with C backend) to `ct_loader` for streaming; XES via `iterparse` with `clear()` (stdlib) | Cross-check counts from the OCEL zip with a hand-written scanner (fragile), or skip the OCEL cross-check (fails the BUILD_PLAN item) |
| D4 | Fork: hard-coded schema version 1 (fork change + pin move, rule 10) | Fork patch 7 on `ct-patches`: register version = registry max + 1 when the parsed schema hash changes; same hash = no new version. Tag `v0.4.1-ct.3`; pin moves after its tests and `make gate2` stay green | Wipe and re-register the pack on every change (`make foundry-reset`, loses versions and audit) |
| D5 | Fork patch 4b: deletes and link re-targets (fork change + pin move) | Add `deleteObject` / `deleteLink` operations and `replaceExisting: true` for many-to-one links to `POST /api/v1/bulk/upsert`; same auth, batch and audit rules; deletes are soft deletes with a version. Needed for the **slice filters** (rows that leave the slice) and to remove the 10,301 fixture rows. Ships in the same tag as D4 | No 4b: `make foundry-reset CONFIRM=yes` empties open-foundry once, then bridge only the slice; later slice changes and re-targets need another reset (data deletion each time, rule 10) |
| D6 | `srcRecordId @unique` (ADR-16; spec Q8 of the Phase 2 bridge spec) | **Drop `@unique`, keep `@indexed`.** The ODL unique index is per tenant on `srcRecordId` alone, while `ont` is unique on `(_src_system, _src_record_id)`; two sources (BPI and the simulated log) or the (invoice ID, order) key for reused invoice IDs can collide, and the extra unique index slows the bulk load. `id` (the key, which contains the source) stays the unique handle. Needs D4 first | Keep `@unique` and make `srcRecordId` = `<source>.<record id>` (changes the meaning of the column vs `ont`) |
| D7 | Keeping planting code, seeds and `answer_key.json` out of learner material | A **new private repo** `KanavjeetS/ct-trainer` (free), cloned at `trainer/` (already git-ignored here). It holds the planter, the hidden-set seed and `answer_key.json`. Seeds come from env `CT_PLANT_SEED_PUBLIC`/`_HIDDEN`, never committed. Planted values go into `ont` with the property's own class; the per-value record goes to schema `trainer` in Postgres, owned by a new `ct_trainer` role with no grant to `ct_app` or `ct_bridge`. Nothing planting-related goes to the public open-foundry fork. CI: gitleaks rule + a test that fails on `answer_key`, `trainer` or `plant_seed` in `git ls-files` | Keep `trainer/` local only, git-ignored, no remote (no backup; one laptop failure loses the answer key) |
| D8 | Planted set size (the ontology document adds R7 and R8, and says R8 tests must use planted late payments; DESIGN §10 has 24 = R1–R6 × 3 + 3 DQ + 3 cross-object) | Keep the 24 + 20 of DESIGN §10 and add **R7 × 3 and R8 × 3** as a separate group: 30 planted + 20 controls; the hidden set has the same shape with its own seed | Exactly 24 + 20 (R7/R8 tested only by Zen fixtures in Phase 4) |
| D9 | Three-way match tolerance (open since Phase 2; planting needs it now, because "within tolerance" controls and "7% over" cases are sized from it) | Decide before task 3.14. Planting can support both: controls inside **both** (±€1 and 2% / €50), planted cases outside both | ±1 (ontology document) or 2% / €50 (DESIGN §6) only |
| D10 | Rule 2 ("no writes to ERPNext except through `actions/`") vs DESIGN §5 (bulk projection with `bench execute`, historical holds by `db_set`) | Accept the projection as the **one documented exception**: it runs only inside the backend container against a fresh or golden site, before any learner access, writes `ct_scenario_ts`, and records one load audit row per run in `ops`; recorded in ADR-17 | Route the projection through `actions/` (Phase 5 does not exist yet; would block Phase 3) |
| D11 | Where the projection code runs | A module `ct_hooks/projection/` inside our `ct_hooks` app (image rebuild with the same ERPNext pin), reading a sample file (JSONL) that `ct_loader` writes to a mounted `data/work/` path; run as `bench --site <site> execute ct_hooks.projection.run` | Copy a script into the container per run (the probe's way; not reproducible) |
| D12 | Synthetic LEI keys | Key synthetic entities `le.syn.<lei>` with `_src_system = 'synthetic'` (they are not GLEIF records); real GLEIF structure is used only as the generator's input | `le.gleif.<lei>` as in the Phase 2 table (labels a synthetic entity as a GLEIF record) |
| D13 | Sample and live window | Company `companyID_0000`; 1,500 whole POs stratified by flow type × spend area, seed 20261213, always including every item touched by a planted case; cutover **1 Nov 2018** (DESIGN §5 example) | A smaller first sample (500) if task 3.1 measures a projection rate below 1 PO per second |
| D14 | Money | **Nothing costs money.** No paid services, no AWS. The trainer repo is a free private GitHub repo | — |

## Tasks

Model routing (CLAUDE.md): Opus writes each spec and reviews; Haiku 5.5 high writes the failing tests
first, then the code; Sonnet wires compose, Makefile, migrations runner and CI. "‖" in the last
column names tasks that can run in parallel because they touch different files.

| # | Task | Files | Model | Depends on | Verification | Parallel |
| --- | --- | --- | --- | --- | --- | --- |
| 3.1 | Assumption checks and measurements: XES attribute names on the full file (streamed), OCEL top-level layout, distinct vendor and user counts, peak RAM of a 100k-event COPY, ERPNext rate on 50 POs in a scratch site (created and dropped by the task), unique-index cost on the bulk route | notes in this plan | Opus (Haiku for the scripts) | — | Numbers written here; plan amended if anything differs | — |
| 3.2 | `0007_stg_bpi.sql`: typed `stg` tables for BPI events and cases, OCEL objects/events/e2o, simulated log; `ts_quality`, `tie_group`; grants per ADR-11/15 | `infra/postgres/migrations/0007_stg_bpi.sql` | Haiku (tests: Opus spec) | 3.1 | Live migration test: tables, constraints, grants; idempotent apply | ‖ 3.3, 3.5 |
| 3.3 | Land: copy manifest rows (SHA-256, licence, version) into `raw.manifest`; check hashes before every stage run | `loader/src/ct_loader/land.py`, tests | Haiku | — | Unit tests; re-run = 0 new manifest rows; a changed file is refused | ‖ 3.2, 3.5 |
| 3.4 | Streaming XES stager (`iterparse` + `clear()`, `COPY` in batches of 50k, ordering by `(timestamp, event_id)` with a deterministic event id) | `loader/src/ct_loader/stage_xes.py`, tests with a 3-trace fixture | Haiku | 3.2 | Unit tests; live: G3.1 counts; peak RSS < 1 GiB | ‖ 3.6, 3.7 |
| 3.5 | Simulated P2P log loader (ONTOLOGY_REQUIREMENTS §6): stage `02_p2p.xml`, invoice key per (invoice ID, order), one derived PoItem per order, DQ1 rows for reused IDs | `loader/src/ct_loader/sim_p2p.py`, tests | Haiku | 3.2 (DDL only) | G3.7 numbers as tests | ‖ 3.3, 3.4 |
| 3.6 | Streaming OCEL stager and the XES↔OCEL cross-check (D3) | `loader/src/ct_loader/stage_ocel.py`, `crosscheck.py` | Haiku | 3.2, D3 | G3.2; differences in the DQ report | ‖ 3.4, 3.7 |
| 3.7 | DQ flags in `stg`: pre_2018, future, tied; DQ report section for BPI | `loader/src/ct_loader/dq_bpi.py`, `dataplane/.../dq_report.py` (one section) | Haiku | 3.2 | G3.4 counts; values unchanged (hash of source columns before/after) | ‖ 3.4, 3.6 |
| 3.8 | Ontology builder: stg → `ont` for every BPI type, links from shared events, `ont.event_object`, row hash, upsert on keys (`.` separator, ADR-16), `_load_id`; catalog rows for every column | `loader/src/ct_loader/build_ont/*.py`, `0008_ont_catalog_bpi.sql` | Opus spec, Haiku | 3.4, 3.7 | G3.3, G3.5, G3.8 (build part) | — |
| 3.9 | Synthetic generators (seeded, versioned, each output tagged): qty × price to net value, supplier invoice numbers, promised dates, authority matrix and approvers (no `batch_*`), synthetic LEIs (ISO 17442, checked absent from GLEIF L1 read from the zip without extracting), vendor→LEI stratified (parents, repex, lapsed), supplier email threads | `loader/src/ct_loader/synth/*.py` | Opus spec, Haiku | 3.8 (keys), D12 | G3.6; two runs give equal hashes | sub-generators ‖ each other (one file each) |
| 3.10 | Fork patch 7: schema version (D4), test first | fork `packages/api/src/schema-loader.ts`, registry tests | Haiku | **D4 approved** | Fork unit tests; a changed pack registers v2, an unchanged one keeps v1 | ‖ 3.11 (different files) |
| 3.11 | Fork patch 4b: delete operations and `replaceExisting` (D5), test first; `security-reviewer` SR5 (auth, tenant, audit of deletes) | fork `bulk-route.ts`, `bulk-upsert.ts`, memory provider, spi | Haiku; Opus SR5 | **D5 approved** | Fork unit tests; delete creates a version and an audit row; re-target succeeds | ‖ 3.10 |
| 3.12 | Tag `v0.4.1-ct.3`, push the fork, move the pin, rebuild images, update OPEN_FOUNDRY.md | submodule, `docs/OPEN_FOUNDRY.md` | Sonnet | 3.10, 3.11 | `make gate2` still 56/56 | — |
| 3.13 | Pack changes: drop `@unique` on `srcRecordId` (D6), any property 3.8 adds; regenerate `provenance.yaml` | `packs/p2p/schema/*.odl`, `provenance.yaml` | Haiku | 3.12, D6 | Pack registers v2 in production mode; parity test green | — |
| 3.14 | Trainer repo and separation (D7): create `ct-trainer`, `trainer` schema + `ct_trainer` role (migration 0009), gitleaks rule, `ls-files` CI test | `infra/postgres/migrations/0009_trainer.sql`, `.gitleaks.toml`, `tests/test_no_trainer_files.py` | Sonnet (repo, CI), Haiku (tests) | **D7 approved** | G3.12 separation items | ‖ 3.8, 3.9 |
| 3.15 | Planter in `trainer/` (separate seed): public and hidden sets per D8/D9, writes planted values to `ont` with the property's class, per-value record to `trainer.planted_value`, `answer_key.json` to `trainer/` only | `trainer/` repo only | Opus spec, Haiku | 3.9, 3.14, D8, D9 | Planted counts; learner-side query cannot tell a planted value by class or `_src_system`; Opus review of separation | — |
| 3.16 | Bridge slice filters (ADR-6) and delete/re-target use; remove fixture rows | `dataplane/.../bridge/reader.py`, `run.py`, `reconcile.py` | Haiku | 3.12, 3.13, sample from 3.17 | G3.9 | — |
| 3.17 | Sampler: 1,500 whole POs stratified (D13), always including planted items; live-window split; writes `data/work/sample.jsonl` and its hash | `loader/src/ct_loader/sample.py` | Haiku | 3.8, 3.15 | Same seed = same file hash; stratum shares within 1 point of the population | — |
| 3.18 | ERPNext bootstrap in `ct_hooks`: company `companyID_0000`, warehouse types (`Transit`), supplier group, UOM, items per Material, fiscal years 2017–2019, custom fields `ct_scenario_ts`, `ct_action_id` (unique), BPI user → ERPNext user map | `erpnext/ct_hooks/ct_hooks/projection/bootstrap.py`, `custom_fields.py` | Haiku | 3.1, D11 | Live on a scratch site: bootstrap twice = no changes | ‖ 3.8–3.17 |
| 3.19 | Projection (D10, D11): chronological, `set_posting_time = 1`, `make_purchase_receipt` / `make_purchase_invoice`, R4 invoices with no PO link, commit every 500, historical holds by `db_set` + Comment, live window open, `creation` back-fill in one audited SQL pass, `ont.external_id` rows; skip-if-exists by `ct_scenario_ts` + source key | `ct_hooks/projection/run.py`, `loader/src/ct_loader/project.py` (writes the sample, calls `bench execute`) | Opus spec, Haiku | 3.17, 3.18 | G3.10, G3.11 | — |
| 3.20 | Snapshots and `make reset-learner`: drain Repost Item Valuation, clean-base and golden backups to `data/work/backups/` (git-ignored, SHA-256 recorded), restore to a learner site, new `encryption_key`, new API keys, new Administrator password, secrets to `.env` via `make env` pattern, never printed | `infra/scripts/reset_learner.sh`, `ct_hooks/projection/rotate.py`, Makefile | Sonnet (script, Makefile), Haiku (rotate + tests) | 3.19 | G3.13, G3.14; `security-reviewer` SR6 | — |
| 3.21 | Make targets `land stage synth plant build-ont project snapshot seed gate3`; README of `loader/`; compose mount of `data/work` into the backend (read-only) | `Makefile`, `infra/docker-compose.yml`, `loader/README.md` | Sonnet | 3.3–3.20 as they land | `make help` lists them; `make seed` runs land→build-ont→synth end to end | — |
| 3.22 | Gate 3 suite, written right after 3.1 from the table above (red until the end) | `tests/gate3/test_gate3_*.py` | Haiku test-writer, Sonnet target | 3.1 | Red, then green | ‖ 3.2–3.7 |
| 3.23 | Reviews: `code-reviewer` on loader, bridge changes, projection; `security-reviewer` SR5 (patch 4b), SR6 (reset-learner key rotation, trainer separation, no secrets in logs) | — | Opus | each task | Blocker and important findings closed | — |
| 3.24 | Docs: ADR-17 (D1–D14 as built), RUNBOOK "BPI load" and "ERPNext projection" with measured times and RAM, DATASETS (record counts), ONTOLOGY_REQUIREMENTS §6 marked done, OPEN_FOUNDRY patches 4b and 7 | docs | Opus (ADR), Sonnet (docs) | 3.23 | — | — |
| 3.25 | Gate 3 verification with evidence in RUNBOOK (ADR-9: the live parts by hand) | — | Opus | all | `make gate3` green | — |

## Order of work

1. **Can start before approval** (no downloads, no fork changes, no data deletion): 3.1 (the scratch
   ERPNext site is created and dropped by the task itself, as in Phase 0), 3.2, 3.3, 3.4, 3.5, 3.7,
   3.22, then 3.8, and 3.18 on a scratch site. 3.6 waits only for D3 (a new dependency).
2. After D12/D13: 3.9, 3.17.
3. After D4/D5 (fork and pin): 3.10 ‖ 3.11 → 3.12 → 3.13 (D6) → 3.16.
4. After D7/D8/D9: 3.14 → 3.15.
5. After D10/D11: 3.19 → 3.20 → 3.21 → 3.23 → 3.24 → 3.25.

Critical path: 3.1 → 3.2 → 3.4 → 3.8 → 3.9 → 3.15 → 3.17 → 3.19 → 3.20 → 3.25.

## Risks

| Risk | Mitigation |
| --- | --- |
| The existing XES/OCEL connector loads whole files into memory; a naive reuse runs the VM out of RAM | New streaming stagers (3.4, 3.6); peak RSS asserted in tests; heavy steps run with foundry down (D2) |
| ERPNext projection is slow or fails on validation not reached by the probe (item, UOM, submit) | 3.1 measures 50 POs first; bootstrap (3.18) fixes the two known errors; D13 fallback to 500 POs; commit every 500; skip-if-exists makes a resumed run safe |
| v16 refuses receipts/invoices before their PO; 1948 and 2020 events | Chronological load; R4 invoices without PO link; out-of-range events never projected, kept in `ont` as DQ exceptions |
| Fork changes (patch 4b, version fix) break Gate 2 or upstream merges | Test-first, SR5, `make gate2` must stay 56/56 before the pin moves; pin returns to `v0.4.1-ct.2` on failure |
| Bridging too many rows (the whole BPI) blows the 60 s budget | Slice filters (3.16); ADR-6 says the slice shrinks, `ont` does not |
| Answer key or planting seed leaks into the learner repo or the public fork | D7: separate private repo, env-only seeds, `trainer` schema without grants, gitleaks + `ls-files` test, Opus review in 3.15 |
| A planted value is detectable by its provenance class or `_src_system` | Planted values take the class and source of the property they alter (DESIGN §4); test in 3.15 |
| `reset-learner` leaks the golden site's keys | Rotation in the same command, verified by G3.14 (old key 401); SR6 |
| Non-determinism (dict order, float rounding, ties) | Every order by `(timestamp, event_id)`; Decimal for money; output hashes compared across two runs (G3.8) |
| Tolerance (D9) still open when planting starts | Controls sized to pass under both tolerances |

## Inconsistencies found in the kit (not resolved here)

1. CLAUDE.md rule 2 forbids ERPNext writes outside `actions/`, but DESIGN §5 projects with
   `bench execute` and writes historical holds with `db_set` (D10).
2. DESIGN §5 step 4 says learners never get the planting code or seed, but DESIGN §14 lists
   `loader/ (land, stage, synthesize, plant, build, project)` in the **starter repo** (D7 keeps the
   planter out).
3. DESIGN §10 sizes the planted set for R1–R6 + DQ (24); the ontology document adds R7 and R8 and
   asks for planted late payments (D8). The **size of the hidden set** is never given.
4. Three-way match tolerance: ±1 (ontology document) vs 2% / €50 (DESIGN §6) (D9).
5. DESIGN §4 keys `le` by real LEI from GLEIF, while §5 says only synthetic LEIs enter the ontology (D12).
6. CLAUDE.md rule 3 lists four provenance classes; DESIGN §4 has five (`planted`); settled by ADR-10 item 5.
7. Kit BUILD_PLAN Gate 2 ("mock ERPNext") and rule 9 (PR per change) differ from this repo
   (ADR-16 D3, ADR-10 gap 10); already settled, listed for completeness.
