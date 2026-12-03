# Runbook

Operating notes for the local stack, the projection probe, and what we measured. Phase 0 fills the
first two sections; later phases add to them.

## Local stack

Everything runs from the repo root through the Makefile. Secrets come only from `.env`, which
`make env` creates from `.env.example` and fills with random local-only values. Keys you supply
yourself (models, GitHub, AWS, SharePoint) stay blank until you provide them.

| Command | What it does |
| --- | --- |
| `make env` | Create `.env` (never overwrites values) |
| `make build-erp` | Build `ct-erpnext:v16.61.0` (ERPNext layered image plus `ct_hooks`) |
| `make up-core` | Postgres 17 + pgvector and SeaweedFS (bucket `ct-raw`) |
| `make up-erp` | core plus ERPNext on MariaDB 11.8 and Redis, with the `create-site` job |
| `make up-foundry` | core plus open-foundry (production mode), then `make foundry-init` |
| `make up` | all three profiles, then `make foundry-init` |
| `make smoke` | stack smoke tests (needs the stack up) |
| `make stats` | one-off memory and CPU snapshot (`docker stats`) |
| `make down` | stop everything, keep volumes |
| `make reset-db CONFIRM=yes` | drop the local Postgres volume so `infra/postgres/init` runs again |

Ports on the host:

| Service | Port | Profile |
| --- | --- | --- |
| Postgres 17 (`controltower` database) | 5432 | core |
| SeaweedFS S3 | 8333 | core |
| ERPNext (site `erp.localhost`) | 8080 | erp |
| open-foundry API gateway | 4000 | foundry |
| Keycloak (OIDC, `/auth`) | 8180 | foundry |
| OpenFGA | 8280 | foundry |
| open-foundry's AGE Postgres | 5433 | foundry (finding F2: no clash with 5432) |

Compose validation (no stack needed, after `make env`):

```powershell
docker compose --env-file .env -f infra/docker-compose.yml --profile core --profile erp --profile foundry config --quiet
```

### Design notes

- Upstream services are reused with `extends` from the pinned submodules (`erpnext/frappe_docker`,
  `platform/open-foundry`). We add profiles, healthchecks and our env wiring; we do not fork their compose files.
- `OPENFGA_STORE_ID` is created by `make foundry-init`. Until then `.env` holds the placeholder
  `pending-foundry-init`, which keeps `config` valid and stops the api-gateway from starting.
- Two services have no healthcheck, for upstream reasons: OpenFGA (distroless image) and the OTel
  collector (distroless). Dependents wait with `service_started`.
- `ct_hooks` is layered on the ERPNext image from `erpnext/Containerfile`, not from `apps.json`,
  because it has no git remote yet. Once the repository is pushed, it can move into `apps.json`.
- Init SQL in `infra/postgres/init` runs once, on the first start of the volume.

## Projection probe (task 0.13)

Status: pending. Findings go here once the probe has run against the stack.

## Peak memory (task 0.14)

Status: pending. Numbers go here after `make up` is measured with `make stats`.
