# Learner Makefile. scripts/make_starter.py copies this file to Makefile in the starter repository.
# It holds the targets a learner runs and nothing else. `make help` lists them.
# Run `git submodule update --init` once after cloning (platform/open-foundry, erpnext/frappe_docker).

SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# env -u: compose gives a shell-exported value precedence over .env, so a stale OPENFGA_STORE_ID in
# the shell would win over the id that foundry-init wrote. Unsetting it makes .env the only source.
COMPOSE := env -u OPENFGA_STORE_ID docker compose --env-file .env -f infra/docker-compose.yml
ALL_PROFILES := --profile core --profile erp --profile foundry
ERP_TAG ?= v16.61.0
# The open-foundry images report this commit (compose build arg GIT_REVISION); otherwise they say "unknown".
export GIT_REVISION ?= $(shell git -C platform/open-foundry rev-parse --short=12 HEAD 2>/dev/null || echo unknown)

# Services that must be ready before a target finishes (see infra/scripts/wait_stack.sh).
CORE_WAIT := healthy:postgres healthy:seaweedfs exit0:create-bucket
ERP_WAIT := healthy:db healthy:redis-cache healthy:redis-queue exit0:configurator exit0:create-site \
            healthy:backend running:websocket running:scheduler running:queue-short running:queue-long \
            running:frontend
# api-gateway refuses to start until foundry-init writes a real OPENFGA_STORE_ID, so the gateway and
# the services after it are waited on only after the store exists (see `up`).
FOUNDRY_PRE_WAIT := healthy:postgresql exit0:openfga-migrate healthy:openfga
FOUNDRY_POST_WAIT := healthy:keycloak healthy:redis healthy:mock-actions healthy:api-gateway healthy:cel-evaluator healthy:security-service
# The only services whose config reads OPENFGA_STORE_ID (platform/open-foundry/deploy/docker-compose.yaml).
FOUNDRY_STORE_SERVICES := api-gateway security-service

.PHONY: help env up down ps build-erp foundry-init foundry-auth db-migrate gate5-setup \
        py-install web-install test lint gate

help: ## List the learner targets and what each does
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ─── local stack ─────────────────────────────────────────────────────────────

env: ## Create .env from .env.example and fill local-only secrets (never overwrites values)
	bash infra/scripts/local_env.sh

build-erp: env ## Build ct-erpnext:$(ERP_TAG) from erpnext/frappe_docker (needs the submodule)
	ERP_TAG=$(ERP_TAG) bash erpnext/build.sh

up: env ## Start the whole local stack: core, erp and foundry profiles
	@docker image inspect ct-erpnext:$(ERP_TAG) >/dev/null 2>&1 || $(MAKE) build-erp
	$(COMPOSE) $(ALL_PROFILES) up -d
	bash infra/scripts/wait_stack.sh 1200 $(CORE_WAIT) $(ERP_WAIT) $(FOUNDRY_PRE_WAIT)
	$(MAKE) foundry-init
	# Second pass: recreate only the services that read OPENFGA_STORE_ID.
	$(COMPOSE) $(ALL_PROFILES) up -d --no-deps $(FOUNDRY_STORE_SERVICES)
	bash infra/scripts/wait_stack.sh 1200 $(FOUNDRY_POST_WAIT)
	$(MAKE) foundry-auth
	$(MAKE) db-migrate
	@echo "up: ERPNext http://localhost:$${ERP_PORT:-8080}  open-foundry http://localhost:$${API_PORT:-4000}  S3 http://localhost:$${S3_PORT:-8333}"

down: ## Stop the local stack (keeps volumes)
	$(COMPOSE) $(ALL_PROFILES) down

ps: ## Show service status
	$(COMPOSE) $(ALL_PROFILES) ps

foundry-init: env ## Create the OpenFGA store for open-foundry and write its id to .env
	bash infra/scripts/foundry_init.sh

# Needs api-gateway to have pushed the p2p model, so run it after the stack is healthy.
foundry-auth: env ## Keycloak test users, the ct-bridge client and the OpenFGA org tuples
	@while IFS='=' read -r key value || [ -n "$$key" ]; do \
	  case "$$key" in ''|'#'*|*[!A-Za-z0-9_]*) continue ;; esac; \
	  export "$$key=$$value"; \
	done < .env; \
	exec python3 -I infra/scripts/foundry_auth.py

db-migrate: ## Apply infra/postgres/migrations/*.sql to the core Postgres (idempotent; needs core up)
	@cat infra/postgres/migrations/*.sql | \
		$(COMPOSE) --profile core exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -q --single-transaction -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'
	@bash infra/scripts/db_app_role.sh

# ─── dependencies, tests and gates ───────────────────────────────────────────

# No --locked: the starter's pyproject has no workbench member, so the first sync rewrites uv.lock.
py-install: ## Sync every uv workspace member (run by test, lint and gate)
	uv sync --all-packages

web-install: ## Install web/ dependencies from the lockfile (Node 24)
	cd web && corepack pnpm@9.15.4 install --frozen-lockfile

test: py-install ## Unit tests that need no stack (tests that need a database skip themselves)
	uv run pytest -q --no-cov

lint: py-install web-install ## Ruff, ruff format check, mypy and ESLint for web/
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	cd web && corepack pnpm@9.15.4 lint

gate5-setup: env py-install ## Gate 5 site setup on learner1: custom fields, test persons and the authority seed
	mkdir -p data/work
	cp actions/config/authority.json data/work/authority.json
	$(COMPOSE) --profile core --profile erp exec -T backend bench --site learner1.localhost execute ct_hooks.projection.actions_setup.run --kwargs '{"authority_path": "/ct/work/authority.json"}'
	@# the seed needs the owner login from .env: load it in a subshell and print nothing
	bash -c 'set -a; . ./.env 2>/dev/null; set +a; uv run python -m ct_actions.seed'

gate: env py-install ## Gate 2 and Gate 5 acceptance on the live stack (run make up first)
	@# short tracebacks: a failed database login must not print the connection string
	uv run pytest -q --tb=short tests/gate2
	$(MAKE) gate5-setup
	uv run pytest -q --tb=short tests/gate5

# ─── week 1: the raw data (provided scripts; no stack needed beyond the core Postgres) ───────

.PHONY: ingest-demo dq-report e2e eval eval-offline

ingest-demo: py-install ## Load one fixture of every connector into Postgres and check the reruns (week 1)
	uv run python -m ct_dataplane.demo

dq-report: py-install ## HTML data-quality report at build/dq-report.html (week 1; run ingest-demo first)
	uv run python -m ct_dataplane.dq_report

# ─── week 5 and week 6: the workbench and the assistant ─────────────────────────────────────

e2e: web-install ## Playwright end-to-end tests for the workbench (week 5; needs make up)
	cd web && corepack pnpm@9.15.4 e2e

eval-offline: py-install ## Assistant evaluation replayed from the last recorded run: no network, no key (week 6)
	uv run python -m ct_assistant.evals.runner --mode replay

eval: env py-install ## Assistant evaluation against the live model; stops at your spending limit (week 6; needs a key in .env)
	set -a; . ./.env; set +a; uv run python -m ct_assistant.evals.runner --mode live
