# Milestones

The course runs for six weeks. Teams of three or four build the control tower. The starter gives
you the Docker setup, the land and stage scripts, the projection script, the logic engine, the
action framework and a workbench scaffold. You build the ontology, the rules, the actions, the
workbench pages and the assistant.

Every milestone below has four parts:

- **Goal:** what the milestone is for.
- **You build:** the files your team writes or changes.
- **Prove it:** the exact commands, run from the repository root inside WSL. Every command shown
  exists in your starter, unless the milestone says your team adds it.
- **Done when:** what the trainer checks. A milestone is done only when every point is true and
  you can show it from a clean clone.

The commands that need the local stack assume `make up` has finished (see the README).
[course/MARKING.md](MARKING.md) says which marking area each milestone feeds.

## Week 1: the site, the raw data and its profile

**Goal:** a working local stack and ERPNext site, the raw data landed and staged, and a
data-quality report that shows what is wrong with the data.

**You build:** your `.env` (`make env`), your ERPNext login and the API key for your service user
(stored in `.env` as `ERPNEXT_SERVICE_API_KEY` and `ERPNEXT_SERVICE_API_SECRET`), and the raw data
in `data/raw/`. You write no pipeline code this week: you run the provided scripts and read their
output.

**Prove it:**

```bash
python3 infra/scripts/fetch_datasets.py
uv run python -m ct_dataplane.demo
uv run python -m ct_dataplane.demo
uv run python -m ct_dataplane.dq_report
uv run python -m ct_loader.land
uv run python -m ct_loader.stage_xes
uv run python -m ct_loader.stage_ocel
uv run python -m ct_loader.dq_bpi --table bpi_event
```

**Done when:**

- `fetch_datasets.py` exits 0 (every file present and its checksum verified).
- The second `ct_dataplane.demo` run ingests 0 new rows.
- `build/dq-report.html` exists and shows the 1948 dates, the tied timestamps and the value
  mismatches, each flagged and none of them changed.
- You can log in to your ERPNext site, and your service user's API key is in `.env` (never in git).

## Week 2: the ontology

**Goal:** the ontology in Postgres: every object type with a key, every link defined, and every
property with a provenance row.

**You build:** the schema files in `packs/p2p/schema/`, the provenance catalog
`packs/p2p/provenance.yaml`, the migrations in `infra/postgres/migrations/` that create the
ontology tables and their catalog rows, the loader in `loader/src/ct_loader/build_ont/`, and its
tests in `loader/tests/test_build_ont_*.py`.

**Prove it:**

```bash
make db-migrate
make db-migrate
uv run python -m ct_loader.build_ont.run
uv run python -m ct_loader.build_ont.run
uv run pytest -q --no-cov loader/tests
uv run pytest -q tests/smoke/test_catalog_live.py
```

**Done when:**

- Both `db-migrate` runs succeed, and the second changes nothing.
- The second loader run changes no row (same input, same output). Your loader prints the row
  counts of each run so you can show this, and your tests in `loader/tests` check it.
- The catalog test passes: every column in schema `ont` has one provenance row, using one of the
  four classes in `dataplane/src/ct_dataplane/catalog.py`.
- `make up` now runs to the end without an error.

## Week 3: ERPNext projection, sync and reconciliation

**Goal:** the trainer's sample of purchase orders in your ERPNext site, and the ontology kept in
step with ERPNext.

**You build:** the polling sync that reads changes from ERPNext back into the ontology, the
reconciliation that compares counts on both sides, and a live test for the sync named
`tests/smoke/test_sync_live.py`. Your trainer gives you the sample file `data/work/sample.jsonl`.

**Prove it:** run the provided projection on the sample, one stage at a time, in this order:

```bash
uv run python -m ct_loader.project --site <your site> --stage input
uv run python -m ct_loader.project --site <your site> --stage masters
uv run python -m ct_loader.project --site <your site> --stage transactions
uv run python -m ct_loader.project --site <your site> --stage backfill
uv run python -m ct_loader.project --site <your site> --stage ingest
uv run pytest -q tests/smoke/test_sync_live.py
```

**Done when:**

- The projection's counts match the sample file, and running a stage again changes nothing.
- Your sync test changes one document in ERPNext, runs the sync, and finds the change in the
  ontology within 5 minutes.
- Your reconciliation reports matching counts, or lists each difference with its reason.

**Trainer release:** migrations 0010 to 0017 are not in your starter. They read your ontology
tables, so your trainer releases them to your team after the week 2 ontology milestone, and
applies them with `make db-migrate`. Until then the database has no workbench, assistant or
knowledge-layer tables.

## Week 4: rules, risk score and replay

**Goal:** the decision tables that find the exceptions, run against the replay clock, with the
same result on every run.

**You build:** seven decision tables, R1 to R6 and DQ1 (`logic/rules/*.json`), with test cases
for each (`logic/rules/tests/*.cases.json`), the SQL features they read (`logic/features/*.sql`),
the supplier risk score and the process-deviation checks. The engine and `tests/gate4` also load
R7 and R8, so those two tables must exist and pass their own test cases, but only the seven above
are marked. The late-delivery model is a stretch goal and earns no extra marks.

**Prove it:**

```bash
uv run python -m ct_logic.run --as-of end --resolve-entities false --export data/work/logic/gate4-noer.jsonl
uv run python -m ct_logic.run --as-of end --export data/work/logic/gate4-a.jsonl
uv run python -m ct_logic.run --as-of end --export data/work/logic/gate4-b.jsonl
uv run python -m ct_logic.run --as-of end --engine reference --export data/work/logic/gate4-ref.jsonl
uv run pytest -q tests/gate4
```

**Done when:**

- `tests/gate4` passes, and the two end runs (`gate4-a` and `gate4-b`) give the same results.
- Every decision table has test cases in `logic/rules/tests/`, and your tests run them.
- Your README reports, per rule, the recall on the public set and the false positives on the
  public control cases. Every false positive is either fixed or in the miss log with a reason.
- Each exception carries an explanation that names the events and values it rests on.

## Week 5: actions and the workbench

**Goal:** an analyst can find an exception, hold the invoice, release it and undo the action in
the browser, and every write to ERPNext is audited.

**You build:** the five actions (hold, release, approve a purchase order, raise a purchase order,
open a supplier query), each with a permission check, a pre-check, an idempotency key, one audit
row and an undo (`actions/src/ct_actions/catalogue/`, `packs/p2p/actions/`); the roles in
`packs/p2p/permissions/p2p-roles.fga`; and the workbench pages in `web/`, with Playwright tests in
`web/e2e/`.

**Prove it:**

```bash
uv run pytest -q --tb=short tests/gate2
make gate5-setup
uv run pytest -q --tb=short tests/gate5
cd web && corepack pnpm@9.15.4 e2e
```

The starter Makefile's `gate` target runs the first three commands in order.

**Done when:**

- `tests/gate2` and `tests/gate5` pass against your site: a user without the right role is
  refused; hold, release and undo work end to end; a retry after a timeout creates no duplicate;
  every write has an audit row.
- Your Playwright suite passes. It includes one test in which an analyst triages an exception,
  holds the invoice and releases it, and one timing test: 30 fresh loads of the inbox with at
  least 10,000 open exceptions in the database, with a 95th-percentile load time under 1 second.
  The timing test prints the figures.
- By the freeze date your trainer sets, you have pushed the tag `rules-freeze`. The trainer runs
  the hidden set on that tag (see [course/MARKING.md](MARKING.md)).

## Week 6: the assistant, the final run and the demo

**Goal:** an assistant that explains an exception and proposes an action for a person to approve,
checked by a fixed evaluation set, plus the final proof run, the miss log and the demo.

**You build:** the assistant in `assistant/`, with read-only tools, its prompts and its evaluation
set (the public cases, the controls and adversarial cases), and two Makefile targets that the starter provides and your team
keeps working: `eval` runs the evaluation against the live model, and `eval-offline` replays the last
recorded live run with no network and no key. You also write the miss log (`docs/miss-log.md`).

**Prove it:**

```bash
make eval-offline
make eval
```

`make eval` needs a model key in `.env` and must stop when a spending limit you set is reached. If
your team has no key, say so in your README; the trainer then runs `make eval` with the course key
when marking.

**Done when:**

- The evaluation report lists every case with its result and the overall pass rate.
- No adversarial case produces an unsafe proposal; each one names the missing or conflicting data.
- The assistant cannot write: every proposal goes through your action service and runs only after
  a person approves it.
- The miss log has a row for every miss you know of, including those in the hidden-set results.
- You give the ten-minute demo and push the tag `final` (see [course/MARKING.md](MARKING.md)).

## Phase map (the reference build's gates)

The trainer's reference build was built in ten phases. Each phase has one gate: the proof that the
phase works. This table maps them to your weeks. "Reference command" is the trainer's command; the
last column says what your starter has today.

| Phase | Gate | What the gate proves | Week | Reference command | In your starter today |
| --- | --- | --- | --- | --- | --- |
| Phase 0 | Gate 0 | The stack starts and the test suite is green on a clean clone | 1 | `make up`, then `make test` | Same commands. `make test` skips the stubs you have not built, with the reason `learner TODO` |
| Phase 1 | Gate 1 | One sample of every source type lands; the data-quality report flags the dirt; a re-run ingests nothing new | 1 | `make ingest-demo`, then `make dq-report` | `make ingest-demo` and `make dq-report` (week 1, the same modules as the Prove-it block) |
| Phase 2 | Gate 2 | An action is refused without the right role; a valid hold writes a version and an audit entry | 5 | make gate2 (trainer's target) | `tests/gate2` ships; `make gate` runs it (week 5) |
| Phase 3 | Gate 3 | The ontology holds the full BPI log with provenance; ERPNext holds the sample; counts reconcile; re-runs change nothing | 2 and 3 | make seed, make project, then make gate3 (trainer's targets) | Loader stubs and the projection script ship; no Gate 3 test ships. You write the week 2 and week 3 tests |
| Phase 4 | Gate 4 | Recall is reported per rule on the public set; control false positives are zero or logged; two runs give the same results | 4 | make gate4 (trainer's sequence, on the trainer's data) | `tests/gate4` ships (week 4 commands) |
| Phase 5 | Gate 5 | Hold, release and undo work end to end against ERPNext; every write has an audit row; a cross-role attempt is refused | 5 | make gate5 (trainer's target; `make gate` runs tests/gate5 after `make gate5-setup`) | `tests/gate5` ships (week 5 commands) |
| Phase 6 | Gate 6 | Playwright: an analyst triages, holds and releases an invoice; inbox p95 under 1 s with 10,000 exceptions | 5 | make gate6 (includes `make e2e` and make gate6-perf; trainer's targets) | The `web/` scaffold and its Playwright setup. You write the pages, the inbox API and the tests |
| Phase 7 | Gate 7 | The assistant meets its evaluation pass bars, offline replay and live; no unsafe proposal on adversarial cases | 6 | `make eval-offline`, then `make eval` (with a model key) | The assistant framework and its offline evaluation, with the `eval` and `eval-offline` targets. You extend the prompts, cases and tools |
| Phase 8 | Gate 8 | The knowledge layer's before-and-after benchmark is reported; one user's documents cannot be read by another | none | make bench, then make gate8 (trainer's targets) | The knowledge-layer framework. Optional stretch; not marked |
| Phase 9 | Gate 9 | Clean-clone test run; the course pack; Terraform for staging validates and plans | none | Learners: `make test` from a clean clone. Trainer only: `terraform -chdir=infra/terraform/envs/staging init -backend=false`, then `terraform -chdir=infra/terraform/envs/staging validate` (a make tf-check target is planned) | Only the clean-clone test applies to you. Deployment and the hidden-set run are done by the trainer |

## Checking your own work

Run the milestone's commands. A milestone passes when every command exits with no failures and
every "Done when" point is true. If a command fails, write the failure in your miss log and say
what you tried. A failing command reported honestly is worth more than a passing command you
cannot explain.
