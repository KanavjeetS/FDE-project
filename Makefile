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
        seed bench eval reset-learner \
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

lint: py-install-core web-install ## Ruff, ruff format check, mypy strict, and ESLint for web/
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	cd web && corepack pnpm@9.15.4 lint

test: test-py test-web smoke ## Python and web unit tests, then the stack smoke tests (needs make up first)

# Keep dependency sync inexact in the core path: running tests must not uninstall
# the deliberately installed, heavyweight OCR extra from a developer environment.
.PHONY: py-install-core py-install
py-install-core: ## Locked base toolchain for the offline lint and test suite (no OCR needed)
	uv sync --locked --all-packages --inexact

py-install: ## Full toolchain including optional binary-document conversion and OCR
	uv sync --locked --all-packages --extra documents

test-py: py-install-core ## Python unit tests across the uv workspace (coverage gate 85%), then ct_hooks host tests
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

# ─── workbench (Phase 6; PHASE_6_PLAN task 6.11) ─────────────────────────────

.PHONY: webapi web-dev web-preview gate6 gate6-perf

webapi: env py-install ## Run the workbench BFF on 127.0.0.1:$${WEBAPI_PORT:-8090} (Phase 6)
	set -a; . ./.env; set +a; uv run python -m ct_webapi

web-dev: web-install ## Vite dev server on :5173, proxies /api to the webapi (Phase 6)
	cd web && corepack pnpm@9.15.4 dev

web-preview: web-install ## Build web/ and serve it with `vite preview` on :4173, proxies /api (Phase 6)
	cd web && corepack pnpm@9.15.4 build && corepack pnpm@9.15.4 exec vite preview --host 127.0.0.1 --port 4173 --strictPort

gate6: env py-install web-install ## Gate 6 acceptance: workbench e2e, perf, a11y, boundaries on learner1 (Phase 6)
	bash scripts/gate6.sh

gate6-perf: env py-install ## Gate 6 check G6.3: read API p95 for GET /api/inbox (needs webapi running)
	mkdir -p data/work/gate6
	set -a; . ./.env; set +a; uv run python -m tests.gate6.perf_inbox --requests 200 --out data/work/gate6/perf.json

# ─── assistant (Phase 7; PHASE_7_PLAN task 7.11) ─────────────────────────────

.PHONY: eval eval-offline gate7 assistant-run

eval: env py-install ## Assistant evaluation, live model, stops at CT_EVAL_BUDGET_USD (Phase 7; needs a credential in .env)
	set -a; . ./.env; set +a; uv run python -m ct_assistant.evals.runner --mode live

eval-offline: py-install ## Assistant evaluation replayed from the last recorded run; no network, no secrets (Phase 7)
	uv run python -m ct_assistant.evals.runner --mode replay

gate7: env py-install ## Gate 7: ct_assistant unit tests, tests/gate7, then the live eval (Phase 7)
	uv run pytest -q --tb=short assistant/tests tests/gate7
	$(MAKE) eval

assistant-run: env py-install ## Run the assistant on one exception: make assistant-run EXC=<exception id> (Phase 7)
	@if [ -z "$(EXC)" ]; then echo "usage: make assistant-run EXC=<exception id>"; exit 1; fi
	set -a; . ./.env; set +a; uv run python -m ct_assistant.cli run --exception "$(EXC)"

# ─── knowledge layer (Phase 8; PHASE_8_PLAN task 8.10) ───────────────────────

.PHONY: kl-models kl-corpus kl-ingest kl-mcp bench gate8
APPROVE_DOWNLOAD ?=

kl-models: py-install ## Download the pinned local embedding model, needs APPROVE_DOWNLOAD=yes (Phase 8)
	@if [ "$(APPROVE_DOWNLOAD)" != "yes" ]; then echo "refused: this downloads model weights from the internet. Run: make kl-models APPROVE_DOWNLOAD=yes"; exit 1; fi
	uv run python -m ct_knowledge.ingest.embed --download

kl-corpus: py-install ## Write the seeded synthetic corpus to data/raw/enterprise/ (Phase 8)
	uv run python -m ct_knowledge.corpus

kl-ingest: env py-install ## Land, chunk, embed and link the corpus into the kl schema; idempotent (Phase 8)
	set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_knowledge.ingest.pipeline

kl-mcp: env py-install ## Run the knowledge MCP server on 127.0.0.1:$${KL_MCP_PORT:-8765} (Phase 8)
	set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_knowledge

bench: env py-install ## Knowledge-layer before/after benchmark: build/kl-bench/report.md and results.json (Phase 8)
	set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_knowledge.bench.report --disposable-db "$${BENCH_DISPOSABLE_DB:?name the dedicated local ct_bench_* fixture}" --run-id "$${BENCH_RUN_ID:?generate a fresh benchmark invocation ID}"

.PHONY: agent-bench-static agent-bench
AGENT_BENCH_BUDGET_USD ?= 10
REPS ?= 1
agent-bench-static: env py-install ## Agent benchmark, static: characters and estimated tokens per arm, no model call (reads information_schema; Phase 8)
	uv run python -m ct_assistant.evals.context_bench --mode static

agent-bench: env py-install ## Agent benchmark, live: both arms on the model, stops at AGENT_BENCH_BUDGET_USD (default 10); REPS=N (needs a credential in .env)
	set -a; . ./.env; set +a; uv run python -m ct_assistant.evals.context_bench --mode live --reps $(REPS) --budget-usd $(AGENT_BENCH_BUDGET_USD)

gate8: env py-install ## Gate 8 acceptance: tests/gate8 on the live stack (Phase 8)
	set -a; . ./.env 2>/dev/null; set +a; uv run pytest -q --tb=short tests/gate8

.PHONY: seed-on-hold
APPLY ?=
seed-on-hold: env py-install ## Seed five on-hold invoices on learner1 through the action path; dry run, APPLY=yes holds them (Phase 8)
	set -a; . ./.env 2>/dev/null; set +a; uv run python scripts/seed_on_hold.py $(if $(filter yes,$(APPLY)),--apply,)

.PHONY: reconcile-holds
reconcile-holds: env py-install ## Backfill ont.invoice.on_hold from the action history; dry run, APPLY=yes writes; EXCLUDE=ERP_NAME leaves one (ADR-25)
	set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_actions.reconcile_holds $(if $(filter yes,$(APPLY)),--apply,) $(foreach name,$(EXCLUDE),--exclude $(name))

# ─── hardening and course pack (Phase 9; PHASE_9_PLAN task 9.9) ───────────────
# No target here spends money on its own: tf-apply refuses without APPROVE_SPEND=yes, and every
# AWS-touching script is a Track B step the owner approves (docs/phases/PHASE_9_PLAN.md section 5).

.PHONY: proof-hidden tf-check tf-plan-offline tf-plan tf-apply ci-local deploy deploy-stop deploy-start \
        deploy-destroy staging-smoke backup-all restore-rehearsal provision-learners loadtest \
        check-private course-pack gate9
TF_DIR := infra/terraform/envs/staging
ENV ?= staging
APPROVE_SPEND ?=
N ?= 5
SITES ?= 5
USERS ?= 30
DURATION ?= 10m
LOAD_HOST ?= http://localhost:8080
LOCUST_VERSION := 2.48.0
# Terraform plan without an account: dummy keys, no metadata lookup, offline.tfvars sets offline = true.
TF_OFFLINE_ENV := AWS_ACCESS_KEY_ID=dummy AWS_SECRET_ACCESS_KEY=dummy AWS_DEFAULT_REGION=ap-south-1 AWS_EC2_METADATA_DISABLED=true CHECKPOINT_DISABLE=1

proof-hidden: env py-install ## Hidden-set proof run in a throwaway ct_marking copy (G9.1; needs the core stack)
	set -a; . ./.env 2>/dev/null; set +a; bash infra/scripts/proof_hidden.sh

tf-check: ## Terraform fmt, init -backend=false, validate and checkov; no AWS call (G9.2)
	terraform fmt -check -recursive infra/terraform
	terraform -chdir=$(TF_DIR) init -backend=false -input=false
	terraform -chdir=$(TF_DIR) validate
	uvx checkov -d infra/terraform --quiet --compact

tf-plan-offline: ## Offline plan with dummy keys and offline.tfvars; no AWS call (G9.3)
	terraform -chdir=$(TF_DIR) init -backend=false -input=false
	$(TF_OFFLINE_ENV) terraform -chdir=$(TF_DIR) plan -var-file=offline.tfvars -input=false -lock=false -out=offline.tfplan

tf-plan: ## Real staging plan against the AWS account; read-only, needs staging.tfvars and credentials (Track B)
	@test -f $(TF_DIR)/staging.tfvars || { echo "missing $(TF_DIR)/staging.tfvars (copy staging.tfvars.example and fill it in)"; exit 1; }
	terraform -chdir=$(TF_DIR) init -input=false
	terraform -chdir=$(TF_DIR) plan -var-file=staging.tfvars -input=false -out=staging.tfplan

tf-apply: ## Apply the saved staging plan; REFUSES unless APPROVE_SPEND=yes (creates billable AWS resources)
	@if [ "$(APPROVE_SPEND)" != "yes" ]; then echo "refused: tf-apply creates billable AWS resources. Review the plan from 'make tf-plan', then run: make tf-apply APPROVE_SPEND=yes"; exit 1; fi
	@test -f $(TF_DIR)/staging.tfplan || { echo "no saved plan: run 'make tf-plan' first"; exit 1; }
	terraform -chdir=$(TF_DIR) apply -input=false staging.tfplan

ci-local: ## Local CI substitute on a clean worktree at HEAD; writes build/ci-local/<sha>.json (ADR-24 D1)
	bash scripts/ci_local.sh

deploy: ## Deploy HEAD to staging: make deploy ENV=staging; needs a green ci-local record (Track B)
	@if [ "$(ENV)" != "staging" ]; then echo "make deploy: only ENV=staging exists (got $(ENV))"; exit 1; fi
	bash infra/deploy/deploy.sh $(ENV)

deploy-stop: ## Stop the staging instances (EBS kept; compute and IPv4 billing end)
	bash infra/deploy/stop_start.sh stop $(ENV)

deploy-start: ## Start the staging instances again
	bash infra/deploy/stop_start.sh start $(ENV)

deploy-destroy: ## Print the staging teardown steps; destroys nothing (see infra/deploy/DESTROY.md)
	@cat infra/deploy/DESTROY.md
	@echo "deploy-destroy: nothing was destroyed; follow the steps above by hand after the owner agrees."

staging-smoke: ## Check every staging host runs HEAD and has no unhealthy container (G9.5)
	bash infra/deploy/smoke.sh $(ENV)

backup-all: env ## Checksummed backup set under data/work/backups/ (G9.6; needs core and erp stacks)
	set -a; . ./.env 2>/dev/null; set +a; bash infra/scripts/backup_all.sh

restore-rehearsal: env ## Restore the newest backup set in project ctrestore; stop the dev stack first (G9.6)
	set -a; . ./.env 2>/dev/null; set +a; bash infra/scripts/restore_rehearsal.sh

provision-learners: env ## Create learner1..learnerN from golden: make provision-learners N=5
	set -a; . ./.env 2>/dev/null; set +a; bash infra/scripts/provision_learners.sh $(N)

loadtest: env py-install ## Locust load test: make loadtest SITES=5 USERS=30 DURATION=10m (G9.7; runs locust via uvx)
	mkdir -p data/work/loadtest
	set -a; . ./.env 2>/dev/null; set +a; \
	  export CT_LOAD_SITES="$$(seq -s, 1 $(SITES))"; \
	  uvx --from locust==$(LOCUST_VERSION) locust -f tests/load/locustfile.py --headless --host $(LOAD_HOST) \
	    -u $(USERS) -r 1 -t $(DURATION) --csv data/work/loadtest/run --only-summary; \
	  rc=$$?; \
	  uv run python tests/load/thresholds.py --stats data/work/loadtest/run_stats.csv \
	    --samples data/work/loadtest/samples.jsonl --out data/work/loadtest/verdict.json --scale "$(SITES) sites" || rc=1; \
	  exit $$rc

check-private: py-install ## G9.9: the trainer repo is private and no answer key is in the main repo history
	@test "$$(gh repo view KanavjeetS/fde-project-trainer --json visibility -q .visibility)" = "PRIVATE"
	git -C trainer ls-remote origin >/dev/null
	@test "$$(git log --all --name-only | grep -c answer_key)" = "0"
	uv run pytest -q --no-cov tests/test_no_trainer_files.py

course-pack: py-install ## Build build/starter/ and check it (marking, credits, starter has no key or trainer)
	rm -rf build/starter
	uv run python scripts/make_starter.py
	uv run python scripts/check_course_pack.py

gate9: py-install ## Gate 9 summary: tests/gate9 plus the Terraform, deploy and load-test suites
	@if [ -d tests/gate9 ]; then uv run pytest -q --no-cov --tb=short tests/gate9 tests/terraform tests/deploy tests/load; \
	else echo "tests/gate9 not written yet; running the Track A suites only"; uv run pytest -q --no-cov --tb=short tests/terraform tests/deploy tests/load; fi

reset-learner: env ## Restore a learner site and rotate its keys: make reset-learner SITE=learner1.localhost [FROM=golden|clean-base]
	bash infra/scripts/reset_learner.sh "$(SITE)" "$(FROM)"
