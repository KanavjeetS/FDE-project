# How we use open-foundry

Upstream: https://github.com/syzygyhack/open-foundry (Apache-2.0, TypeScript, pre-1.0;
v0.4.1 on 28 Nov 2026). We use **our own fork**, pinned as a git submodule at
`platform/open-foundry`, and keep our changes on branch `ct-patches`, offering them upstream.

## What it does for us

| Layer in our design | open-foundry feature we use |
| --- | --- |
| Ontology (DESIGN §4) | ODL schema: object types, link types, enums → generated GraphQL + REST |
| Actions (DESIGN §7) | Action manifests: CEL preconditions, effects, webhook side effects, rollback policy, compensation |
| Permissions | OpenFGA relationship-based access, per action permission |
| Audit and history | Versioned objects, audit trail |
| Agent tools | Every action exposed as an AI tool with its required permission |

## What it does NOT do (we build it)

- Connectors beyond JDBC, REST and Debezium CDC: no S3, SharePoint, files, Excel, PDF, images → `dataplane/`.
- De-duplication, document parsing, provenance envelope → `dataplane/`.
- Decision tables, risk scores, models, conformance → `logic/`.
- Idempotent, on-behalf-of ERPNext write-back with exactly-once email → `actions/` (open-foundry's webhook is used only as the trigger, or replaced if Gate 2 fails).
- Knowledge-layer retrieval and the MCP server → `knowledge/`.

## Spike results (1 Dec 2026, dev mode, in-memory storage)

| Check | Result |
| --- | --- |
| Full unit test suite | Passed (~2,100 tests) |
| `p2p` pack loads; GraphQL/REST generated; versions recorded; actions listed as AI tools | Passed |
| Webhook to ERPNext after an action | **Failed as shipped**: body values sent literally (`"dn": "invoice.erpName"`) — `resolveBody` is a pass-through |
| Rollback when ERPNext returns 500 | Passed: 2 attempts, `SIDE_EFFECT_FAILURE`, change compensated |
| Effects keep types | **Bug**: `onHold: true` stored as the string `"true"` |
| Consent | Every object read is consent-checked; objects came back redacted until `CONSENT_DIRECT_CARE_EXEMPTION=true` |
| Preconditions and permissions in production mode | **Not tested** (sandbox blocked Docker Hub and Go modules). In dev mode the CEL evaluator is an allow-all stub |
| JDBC connector throughput | **Not tested** |

## Required patches (Phase 2, each with tests)

1. **Webhook templating** (`packages/actions/src/sideeffects/side-effect-executor.ts`, `resolveBody`, and URL handling in `packages/api/src/server.ts`): resolve `params.*`, target-object fields and `${ENV_VAR}` in url, headers and body; never resolve env vars from body values supplied by users.
2. **Typed effects**: `set:` values that are YAML booleans/numbers stay booleans/numbers.
3. **Consent for non-personal types**: either a pack-level setting that exempts object types without personal data, or a documented deployment configuration.

## Run modes

- **Dev (unit work only):** `NODE_ENV=development DOMAIN_PACKS_DIR=../../packs DOMAIN_PACKS=p2p` — permissions and CEL are stubbed. Never demo in this mode.
- **Production (all demos, gates, deployments):** its compose production profile with Keycloak (OIDC), OpenFGA, CEL evaluator, Postgres+AGE. Gate 2 must pass here.

## Fallback

If Gate 2 fails after the patches (permissions or preconditions not enforced, or throughput
far below target), keep open-foundry only as the ontology/API layer and move action
execution fully into `actions/`. Record the decision as an ADR.

## Pinned submodules (Phase 0, task 0.5)

Checked with `git submodule status` on 2 Dec 2026. Changing a pin needs the Gate 2 suite green (EXECUTION_PLAN risk 2).

| Submodule | Path | Source | Pinned commit | Tag |
| --- | --- | --- | --- | --- |
| open-foundry (our fork) | `platform/open-foundry` | `https://github.com/KanavjeetS/open-foundry.git` (fork of `syzygyhack/open-foundry`) | `601c2e39fb05e07fc20048f3b7d8ce535f415df0` | `v0.4.1-ct.1` |
| frappe_docker | `erpnext/frappe_docker` | `https://github.com/frappe/frappe_docker.git` | `6876402a61a9dc100ce57a1dfaa187817e819a08` | `main` (as of 2 Dec 2026, no tag) |

- The `v0.4.1` tag object is `e877668a…`; it peels to commit `a34d9443…`. The tag is the same in the fork and upstream.
- `v0.4.1-ct.1` (13 Dec 2026, decision D1) is `v0.4.1` plus our patches on the fork branch `ct-patches`: (1) webhook templating, (2) typed effect values, (3) pack-level consent exemption, (4) `POST /api/v1/bulk/upsert`, (5) audited precondition refusals, with their review fixes. This pin is on `phase-2` only. It reaches `main` when Gate 2 is green; if Gate 2 fails, the pin goes back to `a34d9443…`.
- Clone with `git submodule update --init --recursive`. Never move a submodule without updating this table.
- `platform/` holds only the submodule. It has no README, because the submodule path must stay empty for `git submodule add`.
