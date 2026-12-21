# Procure-to-pay control tower: learner starter

This course is six weeks of work for a team of three or four. You build a control tower for
procure-to-pay: a system that reads purchase orders, goods receipts and invoices, finds the
payments and approvals that break the rules, and lets an analyst act on them. The actions write
back to a real ERPNext site, and every action leaves an audit record.

- What to build each week, and the command that proves it: [course/MILESTONES.md](course/MILESTONES.md)
- How your team is marked: [course/MARKING.md](course/MARKING.md)
- Where every dataset comes from, and its licence: [DATA_CREDITS.md](DATA_CREDITS.md)

## What you get

- Docker setup for ERPNext, Postgres and the app (`infra/`, `erpnext/`).
- Land and stage scripts for the raw data, and the ERPNext projection script (`loader/`).
- The data-quality and ingest code (`dataplane/`).
- The logic engine that runs decision tables and records each run (`logic/src/ct_logic`).
- The action framework: the audit writer, the outbox, the ERPNext client (`actions/src`).
- A workbench scaffold (`web/`: React, Vite, Vitest, Playwright) and empty packages for the
  assistant (`assistant/`) and the optional knowledge layer (`knowledge/`).
- Acceptance tests for Gate 2, Gate 4 and Gate 5 (`tests/gate2`, `tests/gate4`, `tests/gate5`) and
  the stack smoke tests (`tests/smoke`).

## What you build

Learner-built files start with the line `TODO(learner)`. Each one is a stub that raises
`NotImplementedError`, or holds no content, until you replace it. List them with
`grep -rl "TODO(learner)" --exclude-dir=.venv .`. They are:

- The ontology: the schema, keys and provenance catalog (`packs/p2p/schema`,
  `packs/p2p/provenance.yaml`), the database migrations that create the ontology tables
  (`infra/postgres/migrations/`), and the loader that builds the ontology from staging
  (`loader/src/ct_loader/build_ont`).
- The rules: the decision tables and their test cases (`logic/rules`), and the SQL features they
  need (`logic/features`).
- The actions: hold, release, approve a purchase order, raise a purchase order and open a supplier
  query, each with its undo (`actions/src/ct_actions/catalogue`, `packs/p2p/actions`), and the
  permission model (`packs/p2p/permissions`).
- The workbench pages in `web/`, and the assistant with its tools, prompts and evaluation set.

A test that imports a stub fails until you replace the stub. Those failures are your to-do list
(see "Your first green test" below).

## Before you start

You need a Windows 11 laptop with WSL2, or a Linux machine. The sizes below come from the
reference build.

| Need | Version or size |
| --- | --- |
| WSL2 with Ubuntu 24.04 | `wsl --install -d Ubuntu-24.04`, run from Windows |
| Docker | Docker Desktop with WSL integration turned on for Ubuntu-24.04. Do not also install `docker.io` inside Ubuntu |
| Python | 3.12. `uv` installs it for you from `.python-version` |
| uv | a current release: `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Node.js | 24, which includes corepack. pnpm 9.15.4 runs through corepack (`corepack pnpm@9.15.4 ...`), so you do not install pnpm yourself |
| git and make | `sudo apt install git make` |
| Memory | 16 GB RAM in the laptop, with 12 GB and 4 GB of swap given to WSL. Copy `infra/scripts/wslconfig.example` to `%UserProfile%\.wslconfig`, then run `wsl --shutdown` |
| Disk | 60 GB free for WSL and Docker. The datasets are about 1.5 GB to download and several GB once unpacked. If less than 15 GB is left, stop and free space |

`bash infra/scripts/wsl_bootstrap.sh --check` reports what is missing or at the wrong version. It
checks for at least 60 GB of disk and 11 GB of memory. Without `--check` it installs the missing
tools, except Docker. It also installs tools you do not need yet (Go, the AWS CLI, Terraform).

Two cautions from the reference build. The full stack uses about 3 GB of memory when idle.
Building the ERPNext image (`make build-erp`, which the first `make up` runs for you) is the
heaviest step; on a 12 GB WSL it can run out of memory, so close other programs while it runs.

## Your first green test

Work inside WSL, in your Linux home folder (not under `/mnt/c`, which is slow).

1. Clone your team's repository and fetch its two submodules: `platform/open-foundry` (the public
   fork, pinned to tag v0.4.1-ct.3) and `erpnext/frappe_docker` (pinned to commit 6876402a).

   ```bash
   git clone <your team repository URL> control-tower
   cd control-tower
   git submodule update --init
   git submodule status
   ```

   `git submodule status` must list both paths, each with a commit id and no `-` in front. A `-`
   means the submodule was not fetched; tell your trainer.

2. Create your `.env`:

   ```bash
   make env
   ```

   This copies `.env.example` to `.env` and fills the local-only passwords with random values. It
   never overwrites a value you have set. Keys you supply yourself, such as a model API key for
   the assistant, stay blank until you add them.

3. Run the unit tests that need no stack:

   ```bash
   uv sync --all-packages
   uv run pytest -q --no-cov dataplane/tests logic assistant/tests knowledge/tests
   ```

   All of these pass on a fresh clone. This is your first green test.

4. Run the whole suite:

   ```bash
   make test
   ```

   On a fresh clone `make test` stops with collection errors. Each error names a test that imports
   a `TODO(learner)` stub (for example the loader's synthetic layer, or the action catalogue and
   worker) or reads a file you have not written yet. They go away as you build each milestone.
   A clean `make test` is part of the Engineering quality mark.

`make help` lists every command in the starter Makefile.

## Starting the local stack

```bash
make up
```

`make up` starts the core, erp and foundry services, waits until each is healthy, sets up the
open-foundry logins and permission store, and then, as its last step, applies every `.sql` file in
`infra/postgres/migrations/` to Postgres (`make db-migrate`).

**`make up` needs your milestone 2 migration.** The starter has no files in
`infra/postgres/migrations/`; writing them is part of milestone 2. Until that folder holds at least
one `.sql` file, `make up` starts every service and then fails at its last step, `db-migrate`. The
services keep running, and `make ps` shows them. After you add a migration, run `make db-migrate`
or `make up` again. `db-migrate` re-applies every file each time, so each migration must be safe to
run twice.

When `make up` finishes it prints the addresses: ERPNext on http://localhost:8080 and open-foundry
on http://localhost:4000. `make down` stops everything and keeps your data.

## Ground rules

1. **Do not look for the trainer's material.** The trainer's folder and the hidden set are not in
   this repository and are not part of the course. Do not try to find them or to infer them from
   the data.
2. **Do not tune rules to the hidden set.** Your rules are frozen before the trainer runs the
   hidden set (see [course/MARKING.md](course/MARKING.md)). Results from a tuned rule set are not
   counted.
3. **Every write to ERPNext goes through your action service.** It needs a permission check, a
   pre-check, an idempotency key, an audit record and a declared undo. A write without an audit
   record caps your team's grade at 50.
4. **Keep the dirt.** Do not fix bad source data (for example the 1948 dates or tied timestamps).
   Flag it in staging. The rules and the report must show it.
5. **Re-running a step changes nothing.** With the same seed and the same input, the output must
   be the same.
6. **Secrets stay local.** Your `.env` stays on your machine. Never commit `.env`, a key or a
   password. The repository's secret scan blocks a commit that contains one.
7. **Report honestly.** Put every miss in the miss log with its root cause. A missing row for a
   known miss is treated as a false claim.

## About the data

The public datasets are the BPI Challenge 2019 purchase-to-pay event log, its object-centric
conversion, several simulated object-centric logs, and the GLEIF Golden Copy for legal-entity
identifiers. Fetch them into `data/raw/` with `python3 infra/scripts/fetch_datasets.py`; run it
with `--dry-run` first to see the plan. The list is in `docs/DATASETS.md`, and the licences and
citations are in [DATA_CREDITS.md](DATA_CREDITS.md).

The exercise data is partly synthetic. Company names, legal-entity identifiers and approval
records that the course generated are **fictional**. They copy the structure of real records and
are tagged `synthetic` in the data. Do not treat them as facts about any real company or person.

The Enron email logs are used for structure and noise only. Do not search for, name or report on
the real people in them.

## Licence

This repository is licensed under the GNU Affero General Public License v3.0 (see `LICENSE`).
Changes you publish from it must stay under AGPL-3.0. The datasets keep their own licences, which
are listed in [DATA_CREDITS.md](DATA_CREDITS.md).

## For trainers

Learners can skip this section.

Build the starter from the reference repository; do not edit it by hand. From the reference
repository root:

```bash
uv run python scripts/make_starter.py --target build/starter
uv run python scripts/check_course_pack.py --starter build/starter
```

`make_starter.py` copies only files that git tracks, as listed in `course/starter.manifest`, writes
the `TODO(learner)` stubs and refuses trainer paths. So commit any change to `course/` before you
build. `check_course_pack.py` must report no FAIL before you publish. Run it on a freshly built
folder: a `.venv` created inside `build/starter` makes it fail on third-party library files.

To publish, make the folder a repository and record both submodules, so that a learner's
`git submodule update --init` fetches them at the pinned versions. The `.gitmodules` file alone
does not do this.

```bash
cd build/starter
git init -b main
git clone https://github.com/KanavjeetS/open-foundry.git platform/open-foundry
git -C platform/open-foundry checkout v0.4.1-ct.3
git clone https://github.com/frappe/frappe_docker.git erpnext/frappe_docker
git -C erpnext/frappe_docker checkout 6876402a
git add -A
git commit -m "Learner starter"
```

Then clone the published repository fresh and check `git submodule status` before you hand it out.

Migrations 0010 to 0017 are not in the starter. Each one reads the learner's own ontology tables
(`ont.*`) by name, so it fails on a database that has not built them. Release them to a team after
its ontology milestone (week 2 in [course/MILESTONES.md](course/MILESTONES.md)) by copying them
into that team's repository, from the reference repository root:

```bash
cp infra/postgres/migrations/0010_synth.sql infra/postgres/migrations/0011_logic.sql \
   infra/postgres/migrations/0012_actions.sql infra/postgres/migrations/0013_actions_hardening.sql \
   infra/postgres/migrations/0014_workbench.sql infra/postgres/migrations/0015_assistant.sql \
   infra/postgres/migrations/0016_kl.sql infra/postgres/migrations/0017_action_hold_writeback.sql \
   <team-repo>/infra/postgres/migrations/
```

The hidden set, its scoring files and the trainer tooling live only in the private trainer
repository. Never copy them into the starter or into a team's repository. Mark each team on the
tag named in [course/MARKING.md](course/MARKING.md), and send back only the results listed there.
