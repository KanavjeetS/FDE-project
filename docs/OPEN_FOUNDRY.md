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

| Check | Result | Phase 2 |
| --- | --- | --- |
| Full unit test suite | Passed (~2,100 tests) | Still green on `ct-patches`, except two known flaky tests (below) |
| `p2p` pack loads; GraphQL/REST generated; versions recorded; actions listed as AI tools | Passed | Pack 0.2.0 loads in production mode |
| Webhook to ERPNext after an action | **Failed as shipped**: body values sent literally (`"dn": "invoice.erpName"`) — `resolveBody` is a pass-through | Fixed by patch 1. The webhook now goes to `actions/` (ADR-7), not ERPNext |
| Rollback when ERPNext returns 500 | Passed: 2 attempts, `SIDE_EFFECT_FAILURE`, change compensated | Kept (`ROLLBACK_ALL` on every manifest) |
| Effects keep types | **Bug**: `onHold: true` stored as the string `"true"` | Fixed by patch 2 |
| Consent | Every object read is consent-checked; objects came back redacted until `CONSENT_DIRECT_CARE_EXEMPTION=true` | Fixed by patch 3; the exemption env is now `false` |
| Preconditions and permissions in production mode | **Not tested** (sandbox blocked Docker Hub and Go modules). In dev mode the CEL evaluator is an allow-all stub | Tested by the Gate 2 suite (task 2.21) |
| JDBC connector throughput | **Not tested** | Not used: the JDBC connector is not wired in v0.4.1. Patch 4 is the load path |

The spike pack's tables in open-foundry's Postgres (`invoice`, `supplier`, `billed_by` and their
history tables) and copies of the schema ledger and registry were moved, not dropped, to schema
`spike_backup` so that `p2p` could register. That schema also holds the backed-up local Keycloak
admin rows, including an old credential row. Drop it once the owner approves (ADR-16).

## Our patches (`ct-patches`, tag `v0.4.1-ct.3`)

Each patch is test-first and reviewed (`code-reviewer`; `security-reviewer` on patches 1 and 4).
Full contract of patch 4 and of the webhook: `docs/API.md`. Decisions: ADR-16.

| # | Patch | Main files | What it does |
| --- | --- | --- | --- |
| 1 | Webhook templating (D5) | `packages/actions/src/sideeffects/webhook-templates.ts`, `side-effect-executor.ts`, `executor/action-executor.ts` | Body and header values that are bare dot-paths (`invoice.erpName`, `params.reason`, `action.id`, `actor.id`) resolve in one pass and keep their type; inserted values are never resolved again. `${NAME}` resolves only in the URL and headers, only for names on `WEBHOOK_ENV_ALLOWLIST`; the URL may not reference `params`, `actor`, `action` or `now`. CR/LF in a header is refused. 4xx except 429 is not retried. Resolved headers never reach logs, audit records or errors. Adds `action: {id, type}` to the side-effect context |
| 2 | Typed effects | `packages/actions/src/parser/index.ts`, `action-executor.ts` | YAML booleans and numbers in `set:` and `properties:` stay typed; `'true'` stays a string |
| 3 | Consent exemption (D7) | `packages/api/src/schema-loader.ts`, `server.ts`, `graphql/resolver-generator.ts`, `rest/route-generator.ts`, the CDM and FHIR routers | `pack.yaml` `consent.exemptObjectTypes` skips the consent check for the listed types in GraphQL and REST; an unknown type fails at boot. `p2p` exempts every type except Employee and Email |
| 4 | Bulk upsert (D2) | `packages/api/src/rest/bulk-route.ts`, `storage-postgres/src/bulk/bulk-upsert.ts`, memory provider, `spi`, `security` (`azp` → `clientId`, `writeRelationships`) | `POST /api/v1/bulk/upsert`: atomic batches of at most 1,000 upserts by caller key, only for an allowed client, role and tenant; one audit record per batch. No AGE mirror writes and no per-row events. Deletes came with patch 4b |
| 5 | Audited precondition refusals (D9) | `packages/actions/src/executor/action-executor.ts` | `PRECONDITION_FAILED` and `PRECONDITION_EVAL_ERROR` write a denied audit record |
| 6 | Compensation without `id` | `packages/actions/src/executor/action-executor.ts` | Undoing an action after a failed webhook no longer writes the `id` alias back, which made Postgres refuse the whole undo. Tag `v0.4.1-ct.2`. Still open: compensation writes no audit record, and a failed one is only logged |
| 7 | Storage schema version (Phase 3 D4) | `packages/api/src/storage-schema-version.ts`, `server.ts`, `spi/src/storage-provider.ts`, `storage-postgres/src/postgres-storage-provider.ts`, memory provider | Boot calls `applySchema(..., { autoVersion: true })`: the storage picks the version from the DDL checksum (same DDL, same version; else `max + 1`) and logs `Storage schema version N (new\|unchanged)`, so a changed pack starts on an existing database. A `uq_` index of a field no longer unique is dropped. Without the option the old behaviour is unchanged |
| 4b | Bulk deletes and re-targets (Phase 3 D5) | `packages/api/src/rest/bulk-route.ts`, `spi`, `storage-postgres/src/bulk/bulk-upsert.ts`, memory provider | The bulk route also takes `deleteObject` (soft, cascades to the object's links), `deleteLink` and `upsertLink` with `replaceExisting` (MANY_TO_ONE only), in the same atomic batch. At most 10,000 cascaded links per batch. Refused on tuple link types. No hard delete. Contract: `docs/API.md` |

Patches 7 and 4b are tag `v0.4.1-ct.3`. Known fork issues: the parser's `UNKNOWN_CEL_VARIABLE`
warning is false on valid manifests (the pack check replaces it); the Postgres hard-delete test can
lose a deadlock (rerun passes) and the `search-latin1` test can fail in teardown.

## Run modes

- **Dev (unit work only):** `NODE_ENV=development DOMAIN_PACKS_DIR=../../packs DOMAIN_PACKS=p2p` — permissions and CEL are stubbed. Never demo in this mode.
- **Production (all demos, gates, deployments):** `make up-foundry` (RUNBOOK "open-foundry"): our compose `foundry` profile with Keycloak (OIDC), OpenFGA, the CEL evaluator and Postgres+AGE, images built locally from the pinned fork commit (`GIT_REVISION`). Every call goes through `api-gateway` on `:4000`, which runs the actions. Tenant `ct` (`OIDC_DEFAULT_TENANT`, `SEED_TENANT`); `CONSENT_DIRECT_CARE_EXEMPTION=false`; `RELATIONSHIP_GRANTER_ROLES=ct_fga_granter`; `ACTIONS_URL` points at `mock-actions` until Phase 5; `BULK_UPSERT_*` allows only `ct-bridge`. Gate 2 must pass here.

## Fallback

If Gate 2 fails after the patches (permissions or preconditions not enforced, or throughput
far below target), keep open-foundry only as the ontology/API layer and move action
execution fully into `actions/`. Record the decision as an ADR.

## Pinned submodules (Phase 0, task 0.5)

Checked with `git submodule status` on 2 Dec 2026. Changing a pin needs the Gate 2 suite green (EXECUTION_PLAN risk 2).

| Submodule | Path | Source | Pinned commit | Tag |
| --- | --- | --- | --- | --- |
| open-foundry (our fork) | `platform/open-foundry` | `https://github.com/KanavjeetS/open-foundry.git` (fork of `syzygyhack/open-foundry`) | `5e4cb7cb4151a36d36dbd688e1c63714518849a2` | `v0.4.1-ct.3` |
| frappe_docker | `erpnext/frappe_docker` | `https://github.com/frappe/frappe_docker.git` | `6876402a61a9dc100ce57a1dfaa187817e819a08` | `main` (as of 2 Dec 2026, no tag) |

- The `v0.4.1` tag object is `e877668a…`; it peels to commit `a34d9443…`. The tag is the same in the fork and upstream.
- `v0.4.1-ct.1` (13 Dec 2026, decision D1) is `v0.4.1` plus our patches on the fork branch `ct-patches`: (1) webhook templating, (2) typed effect values, (3) pack-level consent exemption, (4) `POST /api/v1/bulk/upsert`, (5) audited precondition refusals, with their review fixes. `v0.4.1-ct.2` (owner approved, 13 Dec 2026) adds (6), the compensation fix Gate 2 found. This pin is on `phase-2` only. It reaches `main` when Gate 2 is green; if Gate 2 fails, the pin goes back to `a34d9443…`.
- `v0.4.1-ct.3` (Phase 3, owner decisions D4 and D5) adds patches 7 (storage schema version) and 4b (bulk deletes and re-targets). The pin is on `phase-3`; if Gate 2 fails it goes back to `v0.4.1-ct.2`.
- Clone with `git submodule update --init --recursive`. Never move a submodule without updating this table.
- `platform/` holds only the submodule. It has no README, because the submodule path must stay empty for `git submodule add`.
