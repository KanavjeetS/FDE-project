# Phase 0 — Bootstrap: task list for approval

**Status: APPROVED as proposed, 2 Dec 2026**, including D1 (SeaweedFS, ADR-8), D2 (AGPL-3.0, per ADR-5) and D3 (standard CI runner, ADR-9). Execution waits for Phase −1.

Proposed 2 Dec 2026 (Opus, plan step). This answers PROMPTS.md kickoff step 5 and follows
BUILD_PLAN Phase 0, CLAUDE.md (layout, pins, rules) and EXECUTION_PLAN §2 (model routing).
**Nothing here is built until you approve it.** Work starts once Phase −1 is complete:
Ubuntu set up with `wsl_bootstrap.sh --check` green, the GitHub repo and open-foundry fork
created, and `.env` filled in.

## Versions pinned from upstream (checked 2 Dec 2026)

| Component | Pin | Source |
| --- | --- | --- |
| ERPNext | `frappe/erpnext:v16.61.0` (only v16.61 tag; CLAUDE.md asks for v16.61.x) | GitHub tags; frappe_docker `pwd.yml` uses the same tag |
| Frappe | branch `version-16`, tag v16.61.0 | GitHub tags |
| MariaDB | `mariadb:11.8` | frappe_docker `overrides/compose.mariadb.yaml` |
| frappe_docker | pinned commit of `main` as submodule `erpnext/frappe_docker` | Layered image: `images/layered/Containerfile` (Python 3.14, Node 24, Debian trixie) |
| Postgres + pgvector | `pgvector/pgvector:0.8.7-pg17-bookworm` (Debian) | Docker Hub |
| open-foundry | our fork at tag **v0.4.1**, submodule `platform/open-foundry` | `deploy/docker-compose.yaml` + `docker-compose.prod-test.yaml` (NODE_ENV=production, Keycloak OIDC, OpenFGA) |
| open-foundry toolchain | Node ≥ 24, **pnpm 9.15.4** (corepack) | its `package.json` |
| Object storage (local S3) | **see D1, MinIO is discontinued** | — |

## Findings that change Phase 0

- **F1 — MinIO is gone.** The `minio/minio` repository was archived on GitHub (last release `RELEASE.2025-10-15T17-29-55Z`), Docker Hub no longer has the `minio/minio` image, and quay.io requires auth. BUILD_PLAN names MinIO as local S3, so replacing it is a deviation that needs **ADR-8** (decision D1).
- **F2 — Port clash.** open-foundry's Postgres binds host port `${POSTGRES_PORT:-5432}`, the same as ours (`PG_PORT=5432`). Fix without touching the fork: set `POSTGRES_PORT=5433` for the foundry profile. Its other host ports (Keycloak 8180, OpenFGA 8280, API 4000, CEL 50051, Debezium 8083, Redpanda 19092, Redis 6379, OTel 4317) do not clash with ERPNext (8080) or object storage (8333).
- **F3 — open-foundry is a heavy stack.** It runs 13 services: AGE Postgres, Redpanda, OpenFGA (+ migrate), Keycloak, Debezium, Redis, OTel, the CEL evaluator, api-gateway, ontology-engine, action-executor, sync-engine and security-service. With ERPNext (about 8 containers) and our core services, `make up` is near the 12 GB WSL cap. Phase 0 measures peak memory (`docker stats`) and records it in `docs/RUNBOOK.md`. Compose profiles let later phases start only what they need.
- **F4 — CI runner size.** GitHub's standard runner for **private** repos has 2 vCPU and 7 GB RAM, which cannot hold the full stack. The PR pipeline runs lint, types, unit tests and image builds; the integration job on `main` starts `core` + `erp` only. The `foundry` gate checks run locally until a larger runner is approved (paid, so decision D3).

## Decisions needed before Phase 0 starts

| # | Decision | Recommendation | Alternatives |
| --- | --- | --- | --- |
| D1 (ADR-8) | Local S3 replacement for MinIO | **SeaweedFS 4.56** (`chrislusf/seaweedfs:4.56`, Apache-2.0, released 30 Nov 2026, S3 API on port 8333). The `s3` connector stays boto3 against `S3_ENDPOINT`, so AWS S3 is unchanged in staging and prod. SQS event mode is tested against real S3 + SQS in staging; locally the connector uses listing backfill | Build MinIO from its archived source (unmaintained, so security patches stop); Garage (no bucket notifications) |
| D2 | Licence of the course repo (YOU_PROVIDE open decision 5) | **AGPL-3.0**, as DESIGN ADR-5 recommends (pm4py is AGPL) | MIT, with pm4py kept out of the repo |
| D3 | CI integration runner | **Standard runner** (no cost): `core` + `erp` integration on `main`; foundry checks run locally and at each gate | A paid larger runner for the full stack |

## Tasks

Owners follow the model routing rule. **Opus** plans and reviews, **Haiku (high)** writes
code and tests, and **Sonnet** wires things together. Everything goes on branch `phase-0`,
in small conventional commits.

| # | Task | Files created | Owner | Done when |
| --- | --- | --- | --- | --- |
| 0.1 | Repo layout exactly as in CLAUDE.md; `packs/p2p` from `spike/p2p-pack`; `.gitattributes` (`* text=auto eol=lf`, so Windows editors cannot inject CRLF); `.editorconfig`; `LICENSE` (per D2) | `platform/ dataplane/ loader/ logic/ actions/ assistant/ knowledge/ web/ erpnext/ infra/ tests/` each with `README.md`; `data/README.md`; `docs/RUNBOOK.md`; `docs/API.md` | Sonnet | Tree matches CLAUDE.md; `git check-ignore data/raw/x` is true |
| 0.2 | uv workspace with Python 3.12. Members: `dataplane`, `loader`, `logic`, `logic/conformance` (**a separate member, so pm4py/AGPL stays isolated**, per DESIGN §6), `actions`, `assistant`, `knowledge`. Shared ruff, `mypy --strict`, pytest, and coverage `fail_under = 85` | root `pyproject.toml`, `.python-version`, `uv.lock`, one `pyproject.toml` + `src/ct_<pkg>/__init__.py` per member | Sonnet | `uv sync` clean; `uv run mypy` clean |
| 0.3 | One smoke test per package (import, version), written first | `<pkg>/tests/test_smoke.py` | Haiku | `uv run pytest` green, coverage ≥ 85% |
| 0.4 | `web/`: Vite + React + TS strict, ESLint, Vitest, Playwright config; `packageManager: pnpm@9.15.4`; `.nvmrc` = 24; one Vitest smoke test | `web/package.json`, `vite.config.ts`, `tsconfig.json`, `eslint.config.js`, `src/main.tsx`, `src/App.test.tsx`, `playwright.config.ts` | Sonnet (scaffold), Haiku (test) | `pnpm -C web lint test build` green |
| 0.5 | Submodules: our open-foundry fork at `v0.4.1` → `platform/open-foundry` (URL from `OPEN_FOUNDRY_FORK_URL`); `frappe/frappe_docker` pinned → `erpnext/frappe_docker`. Record both SHAs | `.gitmodules`; `docs/OPEN_FOUNDRY.md` (pinned SHA section) | Sonnet | `git submodule status` shows the pinned SHAs |
| 0.6 | `erpnext/ct_hooks`: an **empty** Frappe app (hooks, modules, patches, pyproject) plus `erpnext/apps.json` (erpnext v16.61.0 + ct_hooks) and the layered-image build | `erpnext/ct_hooks/**`, `erpnext/apps.json`, `erpnext/build.sh` | Haiku | Image `ct-erpnext:v16.61.0` builds; `bench --site <site> list-apps` shows `ct_hooks` |
| 0.7 | `infra/docker-compose.yml` with profiles, healthchecks on every service, secrets only from `.env`:<br>**core**: Postgres+pgvector (init SQL: schemas `raw stg ont feat ops kl`, extensions `vector`, `pg_trgm`) and object storage (per D1, with bucket `ct-raw` created)<br>**erp**: ERPNext from frappe_docker's compose + mariadb/redis/noproxy overrides using our image, plus a one-shot `create-site` job<br>**foundry**: open-foundry's compose + prod-test override (production mode), `POSTGRES_PORT=5433`, `packs/` mounted via `DOMAIN_PACKS_EXTRA_DIRS`, `DOMAIN_PACKS=p2p` | `infra/docker-compose.yml`, `infra/postgres/init/001_schemas.sql`, `infra/env/*.env.example` (names only) | Sonnet | `docker compose --profile core --profile erp --profile foundry config` validates |
| 0.8 | Makefile: every CLAUDE.md command. Targets for later phases fail with `not built until Phase N`. `make test` = Python + web unit tests + `tests/smoke` | `Makefile` | Sonnet | `make help` lists every target |
| 0.9 | Smoke tests (written first): Postgres has the 6 schemas and both extensions; ERPNext `/api/method/ping` returns `pong` and the login page gives 200; open-foundry `/graphql` answers introspection with a Keycloak test-user token (production mode); bucket `ct-raw` exists | `tests/smoke/test_stack.py`, `tests/conftest.py` | Haiku | Green against `make up` |
| 0.10 | Move the mock ERPNext to `tests/mocks/`, with log path and port as arguments (EXECUTION_PLAN G7), plus a test | `tests/mocks/mock_erpnext.py`, `tests/mocks/test_mock_erpnext.py` | Haiku | Test green |
| 0.11 | pre-commit: ruff, ruff-format, mypy, eslint and gitleaks, with a **scoped** allow-list for the spike token in `packs/p2p/actions/hold-invoice.yaml` only (removed in Phase 2, ADR-7) | `.pre-commit-config.yaml`, `.gitleaks.toml` | Sonnet | `pre-commit run --all-files` green |
| 0.12 | GitHub Actions. PR: lint, mypy, Python + web unit tests, gitleaks, build `ct-erpnext` image. `main`: `core` + `erp` integration and smoke (per D3) | `.github/workflows/ci.yml`, `.github/workflows/integration.yml` | Sonnet | CI green on the PR |
| 0.13 | **Projection probe** (EXECUTION_PLAN risk 4.3-1): a throwaway `bench execute` script that projects 50 POs from the BPI XES into a scratch site, to surface v16 validation errors in week 1. Findings go to `docs/RUNBOOK.md`; the code is deleted or folded into Phase 3 | `loader/probe/probe_50.py` | Haiku, reviewed by Opus | A findings list exists; the scratch site is dropped |
| 0.14 | Measure peak memory of `make up` (F3) and add a "Local stack" section to the runbook | `docs/RUNBOOK.md` | Sonnet | Numbers recorded |
| 0.15 | Review: `code-reviewer` (Opus) on the whole branch; fix the findings. `security-reviewer` on 0.7 and 0.11 (secrets handling, gitleaks scope) | — | Opus, then Haiku fixes | No blocker or important findings open |
| 0.16 | Open the PR with `gh` (the `git push` asks you first) with what/why/how tested and the Gate 0 evidence | — | Sonnet | PR open, CI green |

## Gate 0 (you run it)

```bash
git clone <repo> && cd <repo> && git submodule update --init --recursive && cp .env.example .env  # then fill .env
make up && make test
```

Pass when:
- `make up && make test` is green on a clean clone;
- the ERPNext login page and open-foundry `/graphql` both respond;
- CI is green.

## Out of scope for Phase 0

Connectors (Phase 1), open-foundry patches and the full `p2p` pack (Phase 2), company,
fiscal-year and data loading into ERPNext (Phase 3), and any AWS resource (Phase 9).
