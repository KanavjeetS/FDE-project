# P2P Control Tower: the single entry point for local work (CLAUDE.md "Commands").
# `make help` lists every target. Targets for later phases stop with "not built until Phase N".

SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# env -u: compose gives a shell-exported value precedence over .env, so a stale OPENFGA_STORE_ID in the
# shell would win over the id that foundry-init wrote. Unsetting it here makes .env the only source.
COMPOSE := env -u OPENFGA_STORE_ID docker compose --env-file .env -f infra/docker-compose.yml
ALL_PROFILES := --profile core --profile erp --profile foundry
ERP_TAG ?= v16.61.0
# The open-foundry images report this commit (compose build arg GIT_REVISION); otherwise they say "unknown".
export GIT_REVISION ?= $(shell git -C platform/open-foundry rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
ENV ?=
SITE ?=
CONFIRM ?=

# Services that must be ready before a target finishes (see infra/scripts/wait_stack.sh).
CORE_WAIT := healthy:postgres healthy:seaweedfs exit0:create-bucket
ERP_WAIT := healthy:db healthy:redis-cache healthy:redis-queue exit0:configurator exit0:create-site \
            healthy:backend running:websocket running:scheduler running:queue-short running:queue-long \
            running:frontend
# Split in two. api-gateway refuses to start until foundry-init writes a real OPENFGA_STORE_ID, so
# the gateway and the services after it are waited on only after the store exists (see `up`).
FOUNDRY_PRE_WAIT := healthy:postgresql exit0:openfga-migrate healthy:openfga
FOUNDRY_POST_WAIT := healthy:keycloak healthy:redis healthy:mock-actions healthy:api-gateway healthy:cel-evaluator healthy:security-service
# The only services whose config reads OPENFGA_STORE_ID (platform/open-foundry/deploy/docker-compose.yaml).
FOUNDRY_STORE_SERVICES := api-gateway security-service

.PHONY: help env up up-core up-erp up-foundry down ps stats build-erp foundry-init foundry-auth db-migrate reset-db reset \
        lint test test-py test-web smoke e2e \
        ingest-demo dq-report bridge bridge-check gate2 foundry-reset \
        seed bench eval deploy reset-learner \
        land stage sim build-ont synth plant sample remove-fixture project snapshot gate3

help: ## List every target and what it does
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ─── local stack (Phase 0) ───────────────────────────────────────────────────

env: ## Create .env from .env.example and fill local-only secrets (never overwrites values)
	bash infra/scripts/local_env.sh

build-erp: env ## Build ct-erpnext:$(ERP_TAG) (ERPNext layered image plus ct_hooks)
	ERP_TAG=$(ERP_TAG) bash erpnext/build.sh

up: env ## Start the whole local stack: core, erp and foundry profiles
	@docker image inspect ct-erpnext:$(ERP_TAG) >/dev/null 2>&1 || $(MAKE) build-erp
	$(COMPOSE) $(ALL_PROFILES) up -d
	bash infra/scripts/wait_stack.sh 1200 $(CORE_WAIT) $(ERP_WAIT) $(FOUNDRY_PRE_WAIT)
	$(MAKE) foundry-init
	# Second pass: recreate only the services that read OPENFGA_STORE_ID. Without --no-deps compose would
	# also re-run the exited one-shot jobs (create-bucket, configurator, create-site, openfga-migrate).
	$(COMPOSE) $(ALL_PROFILES) up -d --no-deps $(FOUNDRY_STORE_SERVICES)
	bash infra/scripts/wait_stack.sh 1200 $(FOUNDRY_POST_WAIT)
	$(MAKE) foundry-auth
	$(MAKE) db-migrate
	@echo "up: ERPNext http://localhost:$${ERP_PORT:-8080}  open-foundry http://localhost:$${API_PORT:-4000}  S3 http://localhost:$${S3_PORT:-8333}"

up-core: env ## Start only the core profile (Postgres and SeaweedFS)
	$(COMPOSE) --profile core up -d
	bash infra/scripts/wait_stack.sh 300 $(CORE_WAIT)
	$(MAKE) db-migrate

up-erp: env ## Start core and erp (ERPNext on MariaDB and Redis)
	@docker image inspect ct-erpnext:$(ERP_TAG) >/dev/null 2>&1 || $(MAKE) build-erp
	$(COMPOSE) --profile core --profile erp up -d
	bash infra/scripts/wait_stack.sh 900 $(CORE_WAIT) $(ERP_WAIT)
	$(MAKE) db-migrate

up-foundry: env ## Start core and foundry (open-foundry in production mode)
	$(COMPOSE) --profile core --profile foundry up -d
	bash infra/scripts/wait_stack.sh 900 $(CORE_WAIT) $(FOUNDRY_PRE_WAIT)
	$(MAKE) foundry-init
	$(COMPOSE) --profile core --profile foundry up -d --no-deps $(FOUNDRY_STORE_SERVICES)
	bash infra/scripts/wait_stack.sh 900 $(FOUNDRY_POST_WAIT)
	$(MAKE) foundry-auth
	$(MAKE) db-migrate

foundry-init: env ## Create the OpenFGA store for open-foundry and write its id to .env
	bash infra/scripts/foundry_init.sh

# Needs api-gateway to have pushed the p2p model (so run it after the stack is healthy).
# .env is copied into the environment of this one command with `read`/`export` (no `source`, so a
# value with a space or a $ cannot run code). The line is not echoed and nothing prints a value.
foundry-auth: env ## Keycloak test users and ct-bridge client; OpenFGA org tuples; ct_reconcile DB login
	@while IFS='=' read -r key value || [ -n "$$key" ]; do \
	  case "$$key" in ''|'#'*|*[!A-Za-z0-9_]*) continue ;; esac; \
	  export "$$key=$$value"; \
	done < .env; \
	exec python3 -I infra/scripts/foundry_auth.py

db-migrate: ## Apply infra/postgres/migrations/*.sql to the core Postgres (idempotent; needs core up)
	@# Every file runs again in order, in ONE transaction: a later file amends an earlier one
	@# (0004 replaces what 0003 sets up), so no session sees the half-applied state (ADR-14).
	@for f in infra/postgres/migrations/*.sql; do echo "applying $$f"; done
	@cat infra/postgres/migrations/*.sql | \
		$(COMPOSE) --profile core exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -q --single-transaction -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
	@# The application login (ct_app, migration 0005) gets its password from .env (ADR-15).
	@bash infra/scripts/db_app_role.sh

down: ## Stop the local stack (keeps volumes)
	$(COMPOSE) $(ALL_PROFILES) down

ps: ## Show service status
	$(COMPOSE) $(ALL_PROFILES) ps

stats: ## One-off memory and CPU snapshot of the running stack (task 0.14)
	docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}'

reset-db: ## Drop the local Postgres volume so schemas re-initialise (needs CONFIRM=yes)
	@if [ "$(CONFIRM)" != "yes" ]; then echo "refused: this deletes the local Postgres volume. Run: make reset-db CONFIRM=yes"; exit 1; fi
	-$(COMPOSE) --profile core rm -sf postgres
	-docker volume rm ct_pg_data

# ─── quality gates ──────────────────────────────────────────────────────────

lint: py-install web-install ## Ruff, ruff format check, mypy strict, and ESLint for web/
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	cd web && corepack pnpm@9.15.4 lint

test: test-py test-web smoke ## Python and web unit tests, then the stack smoke tests (needs make up first)

py-install: ## Sync every uv workspace member from uv.lock (run by lint and test-py)
	uv sync --locked --all-packages

test-py: py-install ## Python unit tests across the uv workspace (coverage gate 85%), then ct_hooks host tests
	uv run pytest -q --cov --cov-report=term-missing
	@# ct_hooks shares test file names with the workspace (test_run.py), so it is collected on its own.
	uv run pytest -q --no-cov erpnext/ct_hooks/tests

web-install: ## Install web/ dependencies from the lockfile (Node 24; run by lint and test-web)
	cd web && corepack pnpm@9.15.4 install --frozen-lockfile

test-web: web-install ## Web unit tests (Vitest)
	cd web && corepack pnpm@9.15.4 test

smoke: ## Stack smoke tests: needs `make up` first (tests/smoke)
	uv run pytest -q tests/smoke

e2e: ## Playwright end-to-end tests for the workbench (grows with Phase 6)
	cd web && corepack pnpm@9.15.4 e2e

# ─── logic (Phase 4; PHASE_4_PLAN section 7.1, task 4.20) ───────────────────

.PHONY: logic logic-clock logic-replay logic-report leadtime conformance-lab logic-scratch gate4

logic: py-install ## One logic run at the clock, export to data/work/logic (needs the core stack and migrations)
	uv run python -m ct_logic.run --as-of clock --export auto

logic-clock: py-install ## Replay clock: make logic-clock CMD="show" | "set end" | "advance 7d" | "freeze" | "step 7d"
	uv run python -m ct_logic.clock $(CMD)

logic-replay: py-install ## Run the logic at each tick: make logic-replay FROM=2018-02-15T00:00:00Z TO=end STEP=30d
	uv run python -m ct_logic.replay --from $(FROM) --to $(TO) --step $(STEP) --export auto

logic-report: py-install ## Fires per 1,000 items, inbox per analyst, conformance: data/work/logic/report-<as_of>.json
	uv run python -m ct_logic.report

leadtime: py-install ## Lead-time model: train, ship only if it beats the baseline (data/work/models/)
	uv run python -m ct_logic.leadtime.cli

conformance-lab: py-install ## pm4py lab for one flow: make conformance-lab FLOW=THREE_WAY_INV_AFTER_GR (AGPL, lab only)
	uv run python -m ct_conformance.lab --flow $(FLOW)

logic-scratch: ## Build ct_logic_scratch_tpl (init, every migration, the ont_logic.sql fixture) for the live tests
	bash infra/scripts/scratch_logic_db.sh create

gate4: py-install ## Gate 4 sequence on the dev database after Gate 3 planting (PHASE_4_PLAN section 9.1)
	uv run python -m ct_logic.run --as-of end --resolve-entities false --export data/work/logic/gate4-noer.jsonl
	uv run python -m ct_logic.run --as-of end --export data/work/logic/gate4-a.jsonl
	uv run python -m ct_logic.run --as-of end --export data/work/logic/gate4-b.jsonl
	uv run python -m ct_logic.run --as-of end --engine reference --export data/work/logic/gate4-ref.jsonl
	uv run pytest -q tests/gate4
	@echo "gate4: score by hand in the trainer repo: score.py on gate4-a.jsonl and gate4-noer.jsonl (PHASE_4_PLAN 9.2)"

# ─── later phases (kept so `make help` and the CLAUDE.md commands stay complete) ──

reset: ## Reset local data (not built yet; use reset-db for the core Postgres database)
	@echo "make reset: not built until Phase 1 (use: make reset-db CONFIRM=yes for the core database)"; exit 1

ingest-demo: py-install ## Load one fixture of every connector into Postgres and check the reruns (Phase 1)
	uv run python -m ct_dataplane.demo

dq-report: py-install ## HTML data-quality report at build/dq-report.html (Phase 1; run ingest-demo first)
	uv run python -m ct_dataplane.dq_report

# BRIDGE_ARGS: extra flags, e.g. BRIDGE_ARGS=--ont-wins to overwrite values an app action changed.
bridge: env ## Load ont into open-foundry, sync org tuples and reconcile (needs up-foundry)
	@while IFS='=' read -r key value || [ -n "$$key" ]; do \
	  case "$$key" in ''|'#'*|*[!A-Za-z0-9_]*) continue ;; esac; \
	  export "$$key=$$value"; \
	done < .env; \
	exec uv run python -m ct_dataplane.bridge.run $(BRIDGE_ARGS)

foundry-reset: env ## Empty open-foundry's records, audit and tuples (needs CONFIRM=yes; keeps Keycloak)
	@if [ "$(CONFIRM)" != "yes" ]; then echo "refused: this deletes open-foundry's records, audit log and permission tuples. Run: make foundry-reset CONFIRM=yes"; exit 1; fi
	$(COMPOSE) --profile core --profile foundry exec -T postgresql \
	  psql -q -U openfoundry -d openfoundry -v ON_ERROR_STOP=1 -1 < infra/scripts/foundry_reset.sql
	$(MAKE) foundry-auth

gate2: env py-install ## Gate 2 acceptance on the live open-foundry stack (runs real actions)
	@# short tracebacks: a failed database login must not print the connection string
	uv run pytest -q --tb=short tests/gate2

bridge-check: env ## Reconcile only: compare ont with open-foundry, change nothing
	@while IFS='=' read -r key value || [ -n "$$key" ]; do \
	  case "$$key" in ''|'#'*|*[!A-Za-z0-9_]*) continue ;; esac; \
	  export "$$key=$$value"; \
	done < .env; \
	exec uv run python -m ct_dataplane.bridge.run --check

# ─── Phase 3: data pipeline and ERPNext projection (PHASE_3_SPEC_PROJECTION section 1 item 4) ──────
# Order: land → stage → dq → sim → build-ont → synth → plant → sample → bridge → project → snapshot.
# build-ont and synth revert planted values, so seed always runs synth and plant after build-ont.
GOLDEN_SITE ?= golden.localhost
KIND ?=
FROM ?= golden
TRAINER := cd trainer && PYTHONPATH=. uv run python -m ct_trainer.run

land: py-install ## Land the raw dataset files into raw.* with checksums (Phase 3)
	uv run python -m ct_loader.land

stage: py-install ## Stage the BPI XES and OCEL logs into stg.* and run their DQ checks (Phase 3)
	uv run python -m ct_loader.stage_xes
	uv run python -m ct_loader.stage_ocel
	uv run python -m ct_loader.dq_bpi --table bpi_event

sim: py-install ## Load the simulated P2P log and its DQ checks (Phase 3)
	uv run python -m ct_loader.sim_p2p
	uv run python -m ct_loader.dq_bpi --table sim_event

build-ont: py-install ## Build the ontology tables in ont.* from staging (Phase 3; reverts planted values)
	uv run python -m ct_loader.build_ont.run

synth: py-install ## Synthetic layer: terms, prices, authority, LEIs, email (Phase 3; disk guard 15 GB)
	uv run python -m ct_loader.synth.run

plant: ## Plant the public trainer cases and write their answer key (local trainer repo)
	@test -d trainer || { echo "make plant: trainer/ is missing (private repo, not in this one)"; exit 1; }
	$(TRAINER) select --set public
	$(TRAINER) apply --set public
	$(TRAINER) check --set public
	$(TRAINER) key --set public

sample: py-install ## Draw the ERPNext sample of purchase orders to data/work/sample.jsonl (Phase 3)
	uv run python -m ct_loader.sample

remove-fixture: env ## Back up, then delete the fixture slice from ont (needs CONFIRM=yes)
	CONFIRM=$(CONFIRM) bash infra/scripts/remove_fixture.sh

project: env py-install ## Project the sample into ERPNext: site, masters, clean-base, transactions, golden (spec 8.3)
	bash infra/scripts/new_site.sh $(GOLDEN_SITE)
	$(COMPOSE) --profile core --profile erp exec -T backend bench --site $(GOLDEN_SITE) execute ct_hooks.projection.bootstrap.run
	uv run python -m ct_loader.project --site $(GOLDEN_SITE) --stage input
	uv run python -m ct_loader.project --site $(GOLDEN_SITE) --stage masters
	bash infra/scripts/snapshot.sh clean-base $(GOLDEN_SITE)
	uv run python -m ct_loader.project --site $(GOLDEN_SITE) --stage transactions
	uv run python -m ct_loader.project --site $(GOLDEN_SITE) --stage backfill
	uv run python -m ct_loader.project --site $(GOLDEN_SITE) --stage ingest
	bash infra/scripts/snapshot.sh golden $(GOLDEN_SITE)

snapshot: env ## Back up a site as a checksummed snapshot: make snapshot KIND=clean-base|golden [SITE=]
	bash infra/scripts/snapshot.sh "$(KIND)" "$(or $(SITE),$(GOLDEN_SITE))"

seed: py-install ## Whole data pipeline, land through sample (Phase 3); then make bridge and make project
	$(MAKE) land stage sim build-ont synth plant sample

gate3: env py-install ## Gate 3 acceptance on the live core and erp stack
	@# short tracebacks: a failed database login must not print the connection string
	uv run pytest -q --tb=short tests/gate3

gate5-setup: env py-install ## Gate 5 site setup on learner1: custom fields, test persons, ct_service_user, authority seed
	cp actions/config/authority.json data/work/authority.json
	$(COMPOSE) --profile core --profile erp exec -T backend bench --site learner1.localhost execute ct_hooks.projection.actions_setup.run --kwargs '{"authority_path": "/ct/work/authority.json"}'
	@# the seed needs the owner login from .env: load it in a subshell, print nothing
	bash -c 'set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_actions.seed'

gate5: env py-install ## Gate 5 acceptance (actions end to end on learner1); CT_GATE5_RESET=1 restores learner1 from golden first
	@if [ "$(CT_GATE5_RESET)" = "1" ]; then $(MAKE) reset-learner SITE=learner1.localhost FROM=golden; fi
	@$(MAKE) gate5-setup
	@# short tracebacks: a failed login must not print the connection string
	uv run pytest -q --tb=short tests/gate5

actions-api: env py-install ## Run the action webhook service on the host (replaces mock-actions for a manual run)
	uv run python -m ct_actions.api

actions-worker: env py-install ## Run the outbox worker loop on the host
	uv run python -m ct_actions.worker

bench: ## Knowledge-layer before/after benchmark report (Phase 8)
	@echo "make bench: not built until Phase 8 (see docs/BUILD_PLAN.md)"; exit 1

eval: ## Assistant evaluation set, 54 cases, run in CI (Phase 7)
	@echo "make eval: not built until Phase 7 (see docs/BUILD_PLAN.md)"; exit 1

deploy: ## Deploy to staging or prod: make deploy ENV=staging|prod (Phase 9)
	@echo "make deploy: not built until Phase 9 (ENV=$(ENV); see docs/BUILD_PLAN.md)"; exit 1

reset-learner: env ## Restore a learner site and rotate its keys: make reset-learner SITE=learner1.localhost [FROM=golden|clean-base]
	bash infra/scripts/reset_learner.sh "$(SITE)" "$(FROM)"
