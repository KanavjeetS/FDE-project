# Phase 2 — open-foundry integration: task list for approval

**Status: APPROVED on 9 Dec 2026 with D1–D10 as recommended ("Approve all").** Written by Opus from
BUILD_PLAN Phase 2 and Gate 2, EXECUTION_PLAN Phase 2 and risk 2, OPEN_FOUNDRY.md, DESIGN §4 and §7,
ADR-6, ADR-7, ADR-9, ADR-10, ADR-11 and ADR-15, the `odl-domain-pack` skill, and a read of the fork at
`a34d944` (v0.4.1). Branch: `phase-2` (from `main` 339919e). Fork branch: `ct-patches` (not created
yet).

## Prerequisites

| Item | State on 9 Dec 2026 |
| --- | --- |
| Gate 1 passes | Done (PHASE_1_PLAN status, 8 Dec 2026) |
| open-foundry production stack running (`make up-foundry`) | Ran in Phase 0. Docker Desktop was not running when this plan was written, so the running image IDs could not be checked. Task 2.1 checks them |
| Submodule `platform/open-foundry` | Detached at `a34d944` = `v0.4.1`. Fork remote `KanavjeetS/open-foundry`. `ct-patches` does not exist |
| Node 24 + pnpm 9.15.4 in WSL | Node v24.23.0 present. pnpm is not installed, but `corepack pnpm@9.15.4` works, as the Makefile already does |
| Go | Not installed and **not needed**: the CEL evaluator builds inside its own image, and no patch touches it |
| Disk | 942 GB free |
| Owner decisions D1–D10 | **Approved** as recommended, 9 Dec 2026 |

## Findings that change the BUILD_PLAN wording

- **F1 — The bridge reads `ont`, not `stg`** (ADR-6). BUILD_PLAN says "maps `stg` tables". ADR-6 makes
  `ont` the system of record and the bridge a one-way `ont` → open-foundry sync. `ont` is empty until
  Phase 3, so Phase 2 tests the bridge on a seeded fixture (see "Data used in Phase 2").
- **F2 — The webhook goes to `actions/`, not ERPNext** (ADR-7). Gate 2's "webhook reaches the mock
  ERPNext with the real invoice name" conflicts with ADR-7, and the action service is built in Phase 5.
  This plan tests the webhook at the action-service boundary with a contract mock (D3).
- **F3 — v0.4.1 has no bulk load path.**
  - There is no GraphQL or REST bulk API. The only object writes are action mutations and boot seeds.
  - The JDBC connector is not connected to anything: `packages/sync/src/server.ts` is a `/health`
    stub; `api/src/server.ts` (lines 679–687) only checks connector manifests; the overlay engine is
    used only in tests; `fullExtract` orders by `ctid`, which a view does not have.
  - The storage layer has `bulkMutate` (`storage-postgres/.../postgres-storage-provider.ts:561`), but
    nothing exposes it. It runs one operation at a time and has no upsert.
  - So "JDBC connector or GraphQL bulk API" is not a real choice today. This plan adds patch 4 (D2).
- **F4 — Patched code reaches production only through a pin change.** In
  `platform/open-foundry/deploy/docker-compose.yaml` every app service uses `build: context: ..`
  (api-gateway, ontology-engine, action-executor, sync-engine, security-service, cel-evaluator), and
  `infra/docker-compose.yml` reuses them with `extends`. No published images are used. Running patched
  code in production mode therefore means moving the submodule pointer: a pin change under rule 10
  and OPEN_FOUNDRY.md (D1).
- **F5 — Where the patches go:**
  - **Webhooks:** `resolveBody` returns the body unchanged
    (`packages/actions/src/sideeffects/side-effect-executor.ts:212`). `resolveSideEffectConfig`
    resolves only the `data` of `event` side effects (`packages/actions/src/executor/action-executor.ts:953–966`).
    The side-effect context has `actor`, `now`, `params` and the param objects, but **no action id**.
  - **Typed effects:** `toStringRecord` (`packages/actions/src/parser/index.ts:910`, called at lines
    373, 424 and 529) turns every `set:` and `properties:` value into a string. `resolveExpression`
    (`action-executor.ts:1038`) then returns `"true"` as a literal string.
  - **Consent:** the check ignores the object type. `ConsentService.checkSingleObject`
    (`packages/security/src/consent/consent-service.ts:248`) is called for every type from
    `packages/api/src/graphql/resolver-generator.ts` (lines 365, 517, 636) and from the REST routes.
    The upstream compose sets `CONSENT_DIRECT_CARE_EXEMPTION=true` by default, and ours inherits it.
- **F6 — The spike's FGA model cannot work at scale.** The security layer checks
  `user:<sub> can_x <type>:<id>` (`packages/api/src/config.ts:74`). The spike puts role relations on
  each invoice, which needs one tuple per user per invoice. Roles must be given at organisation level,
  with each object linked to the organisation.
- **F7 — The CEL `actor` has only `id`, `roles` and `type`.** "Approver limit covers the total" and "a
  second person over €10,000" cannot be fully written in CEL. CEL enforces the role and segregation of
  duties; the value limits are enforced again by `actions/` in Phase 5.
- **F8 — Precondition refusals are not audited.** `auditDenied` covers only permission and consent
  refusals; precondition failures return without an audit row (D9).
- **F9 — Production-mode details.** Only `api-gateway` runs with `NODE_ENV=production`; the other
  services inherit `development`. Actions run inside `api-gateway` (`server.ts:657`), so every gate
  test goes through `:4000`. `OIDC_DEFAULT_TENANT` and `SEED_TENANT` are unset: tokens without a
  `tenant_id` are refused and seeds land in the `system` tenant. Phase 2 sets one tenant, `ct`.
- **F10 — The spike's `ReleaseInvoice` is incomplete** (EXECUTION_PLAN G4): no side effect and no
  permission precondition. The spike's `HoldInvoice` has a hard-coded token and URL (G5). Both are
  fixed here.

## Decisions needed before Phase 2 starts

| # | Decision | Recommendation | Alternatives |
| --- | --- | --- | --- |
| D1 | How patched code reaches production mode (rule 10, pin change) | Patches go on fork branch `ct-patches`, tagged `v0.4.1-ct.1`. Images are rebuilt locally from that commit (`GIT_REVISION=<sha>`). The submodule pin moves to the tag only after task 2.9 passes. If Gate 2 is not green, the pin goes back to `a34d944` | Keep `a34d944` and mount patched builds only for tests (two code paths, not real production); or wait for upstream to merge and release |
| D2 | Bulk load for the bridge | **Patch 4:** an authenticated `POST /api/v1/bulk/upsert` over `bulkMutate`, adding `upsertObject`/`upsertLink` by primary key, one transaction per batch (≤ 1,000), callable only by a bridge service account. One audit record per batch; ReBAC tuples minted for links. The Python bridge calls it | Connect the JDBC connector in BATCH mode (larger patch: scheduler, key paging, upsert); one action call per object (about 10k round trips through FGA, CEL and audit: unlikely under 60 s); write open-foundry's Postgres tables directly (bypasses versions and audit; fragile on a pre-1.0 schema) |
| D3 | Gate 2 webhook item vs ADR-7 | Reword it: *"the webhook reaches the `actions/` endpoint with the real invoice name"*. A contract mock `tests/mocks/mock_actions.py` (compose service `mock-actions`) records the call and answers `accepted` or `refused`. The ERPNext call itself (`block_invoice` with the same name) is tested in Gate 5. Recorded in ADR-16 | The mock forwards `block_invoice` to `mock_erpnext.py`, so both hops are shown now (throw-away forwarding code) |
| D4 | Where Phase 2 bridge data comes from | Migration `0006_ont.sql` creates the `ont` tables for the 15 types, `ont.property` and `ont.external_id`, and a read-only `ct_bridge` role (ADR-16 amends ADR-15). A seeded fixture generator fills them for the tests; Phase 3's loader writes the same tables | A temporary fixture table outside `ont` (the bridge then changes in Phase 3) |
| D5 | Webhook template rules (patch 1) | Body and header values use the existing bare dot-path form (`invoice.erpName`, `params.reason`, `action.id`, `actor.id`). `${NAME}` is allowed **only in the URL and headers**, never in the body, and only for names on `WEBHOOK_ENV_ALLOWLIST`. The URL may contain no params or object fields (no SSRF or path injection). One pass: inserted values are never resolved again | Mustache `{{…}}` everywhere (clearer, but differs from upstream's effect syntax); URL path placeholders URL-encoded from object fields (BUILD_PLAN wording; more attack surface, not needed for the ADR-7 body shape) |
| D6 | Can `admin` run business actions? | No. `admin` manages the platform (FGA model, users) and is refused every business action (least privilege, segregation of duties) | Keep the spike's behaviour (admin may hold) |
| D7 | Consent (patch 3) | A pack-level setting in `pack.yaml`: `consent: { exemptObjectTypes: [...] }` lists every type except **Employee** and **Email**, which stay consent-gated | Deployment setting `CONSENT_EXEMPT_OBJECT_TYPES` (no pack change; easier to misconfigure); or document `CONSENT_DIRECT_CARE_EXEMPTION=true` only (relies on an NHS-shaped relationship check) |
| D8 | Release over €10,000 | In Phase 2, CEL requires `params.secondApproverId` to be set and different from `actor.id` when `invoice.amountEur > 10000`. Phase 5 makes `actions/` check that the second person approved | A two-step action pair now (`RequestRelease` + `ApproveRelease`) |
| D9 | Audit precondition refusals | Patch 5 (small): call `auditDenied` on `PRECONDITION_FAILED` and `PRECONDITION_EVAL_ERROR` | Accept as is; Gate 2 then checks only that refused calls change nothing |
| D10 | Test users | foundry-init adds the realm roles `buyer`, `ap_clerk`, `ap_manager`, `approver`, `analyst`, `admin`; one test user per role plus `nobody-test` (no role); a `ct-bridge` client-credentials client. `make env` writes the random passwords and the client secret to `.env` (the ADR-15 pattern); values are never printed | Edit the upstream realm import file in the fork |

## Ontology for the pack (DESIGN §4)

Every type has `id: ID! @primary`, equal to the deterministic key `<prefix>.<source>.<natural key>`.
Keys use `.`, not `:`, because OpenFGA rejects `:` and `#` in object ids (owner decision, 12 Dec 2026;
the deviation from DESIGN.md:119 is recorded for ADR-16 in `PHASE_2_ADR16_INPUTS.md`). Every type
also has the row provenance properties `srcSystem`, `srcRecordId`, `loadId`, `loadedAt`. The provenance
class of each property lives in `ont.property`; the pack carries a generated copy,
`packs/p2p/provenance.yaml`, and a CI test checks that the two match (ADR-10 item 5). ERPNext names go
in `erpName` on the operational types and in `ont.external_id`. "Bridged" means the type is in the
open-foundry operational slice (ADR-6).

| Type | Key prefix and source | Main properties (beyond provenance) | Bridged |
| --- | --- | --- | --- |
| Supplier | `sup.bpi.<vendor>` | vendorCode, name (synthetic), blockedForInvoices, contactEmail, riskScore | Yes |
| LegalEntity | `le.gleif.<lei>` | lei, legalName, status (LeiStatus), jurisdiction, reportingExceptions | Yes |
| PurchaseRequisition | `pr.bpi.<doc>_<item>` | createdAt | Sample only |
| PurchaseOrder | `po.bpi.<company>_<doc>` | documentNo, company, docType, status (PoStatus), grandTotalEur, requestedById, erpName | Yes |
| PoItem | `poi.bpi.<doc>_<item>` | flowType (FlowType), spendArea, netValueEur (observed), quantity and unitPriceEur (synthetic), promisedDate (synthetic) | Yes |
| GoodsReceipt | `gr.bpi.<event id>` | postedAt, quantity, valueEur, erpName | Yes |
| Invoice | `inv.bpi.<event id>` | erpName, supplierInvoiceNo (synthetic), amountEur, outstandingEur, status (InvoiceStatus), isReturn, onHold, holdComment, postedAt | Yes |
| Payment | `pay.bpi.<event id>` | clearedAt, amountEur | Yes |
| Material | `mat.bpi.<spend area>_<item type>` | spendAreaText, itemType (a material group) | Yes |
| Employee | `emp.bpi.<user>` | userCode, isSystemActor, approvalLimitEur (synthetic) | Yes (consent-gated) |
| Email | `eml.<source>.<message-id>` | subject, sentAt, direction, status | Supplier queries only (consent-gated) |
| ProcessEvent | `evt.bpi.<event id>` | activity, occurredAt, recordedAt, tsQuality (TsQuality) | No (stays in `ont`); defined for API parity |
| Exception | `exc.<rule>.<object key>` | ruleId (RuleId), ruleVersion, status (ExceptionStatus), severity, subjectKey, valueAtRiskEur | Yes (open ones) |
| Action | `act.ct.<uuid>` | actionType, state (ActionState), requesterId, approverId, aiAssisted, ofActionId, targetKey | Yes |
| AuditRecord | `aud.ct.<uuid>` | actionKey, hashPrev, hash, createdAt | No (the `actions/` hash chain is authoritative, ADR-7); defined read-only |

`Organization` (key `org.ct.<company>`) is a 16th, technical type used only for FGA. If the owner
wants exactly 15, the organisation becomes a property and the bridge writes the FGA tuples directly.

**Links** (cardinality names checked against `packages/schema` in task 2.1):

- OrderedFrom (PurchaseOrder→Supplier, many-to-one); HasItem (PoItem→PurchaseOrder, many-to-one)
- RequisitionFor (PurchaseRequisition→PoItem, one-to-one); ReceiptFor (GoodsReceipt→PoItem, many-to-one)
- InvoiceFor (Invoice→PoItem, many-to-one); BilledBy (Invoice→Supplier, many-to-one)
- Pays (Payment→Invoice, many-to-one); OfMaterial (PoItem→Material, many-to-one)
- IdentifiedAs (Supplier→LegalEntity, many-to-one, `assigned_for_teaching`); ChildOf (LegalEntity→LegalEntity, many-to-one)
- CreatedBy and ApprovedBy (PurchaseOrder→Employee); PerformedBy (ProcessEvent→Employee)
- Touches (ProcessEvent→PoItem, many-to-many, with a `qualifier` property, as in OCEL)
- Concerns (Email→Supplier)
- FlagsInvoice, FlagsPoItem, FlagsPurchaseOrder, FlagsSupplier (Exception→X)
- Resolves (Action→Exception); ActsOnInvoice, ActsOnPurchaseOrder (Action→X); Records (AuditRecord→Action)
- BelongsTo (every bridged type→Organization, for FGA)

**Enums:**

| Enum | Values |
| --- | --- |
| InvoiceStatus | DRAFT, SUBMITTED, PAID, CANCELLED |
| PoStatus | DRAFT, PENDING_APPROVAL, APPROVED, ON_HOLD, CLOSED, CANCELLED |
| FlowType | THREE_WAY_INV_AFTER_GR, THREE_WAY_INV_BEFORE_GR, TWO_WAY, CONSIGNMENT |
| ProvenanceClass | OBSERVED, DERIVED, ASSIGNED_FOR_TEACHING, SYNTHETIC |
| TsQuality | OK, PRE_2018, FUTURE, TIED |
| RuleId | R1–R6, DQ1 |
| ExceptionStatus | OPEN, ASSIGNED, SNOOZED, DISMISSED, RESOLVED |
| ActionState | REQUESTED, ACCEPTED, REFUSED, EXECUTED, FAILED, UNDONE |
| LeiStatus | ISSUED, LAPSED, RETIRED, ANNULLED |
| Severity | LOW, MEDIUM, HIGH |

**Permissions (`p2p-roles.fga`):**

```
type organization
  relations
    define buyer, ap_clerk, ap_manager, approver, analyst, admin: [user]
```

Each bridged type has `define org: [organization]` and these relations:

| Relation | Who |
| --- | --- |
| `viewer` | every role from org |
| `can_hold` | ap_clerk or ap_manager from org |
| `can_release` | ap_manager from org |
| `can_raise_po` | buyer from org (on Supplier) |
| `can_approve` | approver from org (on PurchaseOrder) |
| `can_query` | buyer or ap_clerk from org (on Supplier) |

`admin` gets no `can_*` (D6). User→organisation tuples are written by foundry-init;
object→organisation tuples by the bridge.

**The five actions** (DESIGN §7). Every side effect is `POST ${ACTIONS_URL}/actions/<Type>` with
`Authorization: Bearer ${ACTIONS_TOKEN}`. The body is
`{of_action_id: action.id, action_type, actor_id: actor.id, target_key, erp_name, params}`, and
`rollback.onSideEffectFailure: ROLLBACK_ALL` applies (ADR-7).

| Action (permission) | CEL preconditions (each with an error message) | Effects | Reversible |
| --- | --- | --- | --- |
| HoldInvoice (`can_hold`) | `invoice.status == 'SUBMITTED'`; `invoice.isReturn == false`; `invoice.outstandingEur > 0.0` ("A paid invoice cannot be held"); `invoice.onHold == false`; `size(params.reason) > 0`; `actor.hasRole('ap_clerk') \|\| actor.hasRole('ap_manager')` | onHold = true, holdComment = params.reason | Yes (Release) |
| ReleaseInvoice (`can_release`) | `invoice.onHold == true`; `actor.hasRole('ap_manager')`; `invoice.amountEur <= 10000.0 \|\| (size(params.secondApproverId) > 0 && params.secondApproverId != actor.id)` (D8); `size(params.overrideReason) > 0 \|\| params.exceptionsResolved == true` | onHold = false | Yes (Hold with the saved comment) |
| RaisePurchaseOrder (`can_raise_po` on Supplier) | `supplier.blockedForInvoices == false`; `params.quantity > 0 && params.unitPriceEur > 0.0`; `size(params.approverId) > 0`; `actor.hasRole('buyer')` | createObject PurchaseOrder (DRAFT, requestedById = actor.id), link OrderedFrom | Yes (delete the draft) |
| ApprovePurchaseOrder (`can_approve` on PurchaseOrder) | `po.status == 'DRAFT' \|\| po.status == 'PENDING_APPROVAL'`; `po.requestedById != actor.id`; `actor.hasRole('approver')` (value limit enforced by `actions/`, F7) | status = APPROVED | Yes (cancel, or On Hold, in Phase 5) |
| OpenSupplierQuery (`can_query` on Supplier) | `size(supplier.contactEmail) > 0`; `size(params.draftApprovedBy) > 0`; `params.confirmSend == true`; `actor.hasRole('buyer') \|\| actor.hasRole('ap_clerk')` | createObject Email (OUTBOUND, QUEUED), link Concerns | No (an email cannot be unsent; undo = close the query) |

## Bridge (`dataplane/src/ct_dataplane/bridge/`)

- **Read:** connects as `ct_app` and runs `SET ROLE ct_bridge` (a new `NOLOGIN` role with SELECT on
  `ont` only; migration 0006, ADR-16 amends ADR-15). Reads each bridged type in key order with keyset
  paging, never OFFSET.
- **Map:** `ont` columns → ODL properties, from one mapping table in code checked against
  `ont.property`. Keys pass through unchanged. `_src_system`, `_src_record_id`, `_load_id` and
  `_loaded_at` become `srcSystem`, `srcRecordId`, `loadId` and `loadedAt`.
- **Write:** batches of 1,000 to `POST /api/v1/bulk/upsert` (patch 4) with a `ct-bridge`
  client-credentials token, in tenant `ct`. Objects first, then links, then the object→organisation
  FGA tuples (batches of 100, the OpenFGA write limit).
- **Idempotent:** an unchanged row produces no new version (content hash per row, `ontHash`). A re-run
  reports 0 creates and 0 updates.
- **Reconcile:** after each run, compares counts and key sets per type, and a 1% sample of property
  values, between `ont` and open-foundry; prints rows per second (ADR-6 consequence).
- **Command:** `make bridge` replaces the Phase 0 stub.

**Data used in Phase 2.** Phase 3's BPI loader is what fills `ont` with real data. Phase 2 uses
`bridge/fixture.py`, a seeded generator (seed 20261209) that writes **10,000 object rows** into `ont`
with `_src_system = 'fixture'` and keys such as `inv.fixture.000123`:

| Type | Rows |
| --- | --- |
| Supplier | 150 |
| LegalEntity | 150 |
| Employee | 100 |
| Material | 100 |
| PurchaseOrder | 1,000 |
| PoItem | 3,300 |
| GoodsReceipt | 2,000 |
| Invoice | 2,000 |
| Payment | 1,200 |

17,288 links come on top (corrected from the first estimate of about 12,000; the built fixture also
has 300 requisitions and one Organization, so 10,301 object rows, and 10,300 organisation tuples;
ADR-16). The gate fixtures (one SUBMITTED invoice, one PAID, one held, one
over €10,000) are part of this set, with fixed keys and real-looking ERPNext names such as
`ACC-PINV-2018-00042`. In Phase 3 the same bridge runs unchanged on BPI rows.

## Build order

2.1 assumption checks → fork baseline → patches 1–5, test-first (fork) → reviews of the patches → pin
move (after D1) → `ont` DDL and fixture → pack (schema, FGA, users, actions) → mock-actions → bridge →
Gate 2 suite → reviews → docs → gate. The Gate 2 tests (2.18) are written right after 2.1, so they
fail until the end.

## Tasks

| # | Task | Model | Output | Test first |
| --- | --- | --- | --- | --- |
| 2.1 | Check the assumptions on the running stack: image IDs vs a local build; whether `createObject` keeps a given `id`; link cardinality names; `bulkMutate` speed on 1,000 rows; consent behaviour with the current env; whether action-executor and ontology-engine expose ports | Opus | Note added to this plan; plan amended if anything differs | — |
| 2.2 | Create `ct-patches` in the submodule; `corepack pnpm@9.15.4 install`; record the baseline unit-test run (about 2,100 tests) | Sonnet | Baseline log | Baseline green |
| 2.3 | **Patch 1 tests** (D5): dot-paths resolve in body and headers (nested objects and arrays; a whole-value path keeps its type); `${ACTIONS_URL}`/`${ACTIONS_TOKEN}` resolve in url and headers; `${…}` in the body stays literal; a param value of `${ACTIONS_TOKEN}` or `invoice.erpName` arrives literally (no second pass); an env name not on the allow-list, or unset, fails with an error containing no env value; a param or object field in the URL is refused at manifest parse; CR/LF in a resolved header is refused; 4xx (except 429) not retried, 5xx and transport errors are; resolved headers never in logs, audit records or errors | Haiku test-writer | Failing tests | Red |
| 2.4 | Patch 1 implementation: `resolveBody`, URL and header resolution in `side-effect-executor.ts`; `resolveSideEffectConfig` extended to webhooks; `action: {id, type}` added to the side-effect context; allow-list checked at manifest parse | Haiku implementer | Code on `ct-patches` | 2.3 green |
| 2.5 | **Patch 2**: tests (`set: {onHold: true}` stores boolean `true`; `count: 3` stores 3; `'true'` stays a string; `createObject.properties` and `createLink.properties` the same; CEL `invoice.onHold == false` evaluates after a round trip); fix `toStringRecord` and `resolveExpression` | Haiku | Tests + fix | Red, then green |
| 2.6 | **Patch 3** (D7): tests (an exempt type is returned unredacted without consent in GraphQL single, list, REST and subscriptions; Employee still redacted; an unknown type in `exemptObjectTypes` fails at boot); fix in `pack.yaml` parsing, `resolver-generator.ts`, REST routes | Haiku | Tests + fix | Red, then green |
| 2.7 | **Patch 4** (D2): tests (only the bridge role: other role 403, no token 401; tenant from the token; same key twice = 1 object, 1 version; unchanged row = no new version; batch > 1,000 = 413; one failing row fails its batch atomically; one audit record per batch; link tuples minted) | Haiku | `packages/api/src/rest/bulk-route.ts`, `upsertObject`/`upsertLink` in the SPI and `storage-postgres` | Red, then green |
| 2.8 | **Patch 5** (D9): a precondition failure writes a denied audit record | Haiku | Test + fix | Red, then green |
| 2.9 | Reviews of the patches: `code-reviewer`; **`security-reviewer` SR1 on patch 1 (mandatory)**: template injection, env-variable leaks, SSRF via URL, header injection, recursive expansion, secrets in logs; **SR2 on patch 4**: authorization, tenant isolation, size limits, audit | Opus | Blocker and important findings closed | — |
| 2.10 | After D1: tag `v0.4.1-ct.1`; push `ct-patches` to the fork; move the submodule pointer; rebuild images with `GIT_REVISION`; update the OPEN_FOUNDRY.md pin table and patch list | Sonnet | Pin moved, images rebuilt | Fork unit tests green; openfoundry smoke tests green |
| 2.11 | `0006_ont.sql`: `ont` tables for the 15 types (+ organization), `ont.property`, `ont.external_id`, links, role `ct_bridge`; then the seeded fixture generator | Opus spec, Haiku SQL and generator | Migration + `bridge/fixture.py` | Live test: tables, constraints, grants; `ct_bridge` cannot write; the fixture hashes the same on two runs |
| 2.12 | Pack schema: types, links, enums as above; `pack.yaml` 0.2.0; `provenance.yaml`; the spike's token and URL removed from `packs/p2p` | Haiku | `packs/p2p/schema/*.odl` | Pack loads in production mode; CI parity test: every ODL property has exactly one `ont.property` row |
| 2.13 | FGA model; Keycloak roles, test users and `ct-bridge` client (D10); tenant `ct` (`OIDC_DEFAULT_TENANT`, `SEED_TENANT`); `CONSENT_*`, `ACTIONS_URL`, `ACTIONS_TOKEN`, `WEBHOOK_ENV_ALLOWLIST` in compose and `.env.example` | Haiku (model), Sonnet (foundry-init, compose, `make env`) | `p2p-roles.fga`, `infra/scripts/foundry_init.sh` | OpenFGA model tests: each role → each `can_*`, admin denied |
| 2.14 | The five action manifests | Haiku | `packs/p2p/actions/*.yaml`, `schema/actions.odl` | Parse tests (dev mode); a refusal test per precondition in production mode (`tests/gate2/`) |
| 2.15 | `mock-actions`: records each request (body, headers; token checked against env), answers `202 accepted` or, per test, `409 refused`; compose service under profile `foundry` | Haiku (mock), Sonnet (compose) | `tests/mocks/mock_actions.py` | Unit tests for the mock |
| 2.16 | Bridge contract: mapping table, batch API, CLI, `make bridge` | Sonnet | `bridge/README.md`, Makefile | — |
| 2.17 | Bridge implementation (reader, mapper, writer, FGA tuples, reconciliation) | Haiku | `dataplane/src/ct_dataplane/bridge/*.py` | Unit tests with a fake API; live test: 10k rows, re-run = 0 changes, reconciliation clean, provenance intact; coverage ≥ 85% |
| 2.18 | Gate 2 suite, written early from the spec below (names contain `openfoundry`, so CI skips them under ADR-9); `make gate2` | Haiku test-writer, Sonnet (target) | `tests/gate2/test_openfoundry_gate2.py` | Red until the end |
| 2.19 | Reviews: `code-reviewer` on pack, bridge, wiring; `security-reviewer` SR3 (FGA model, CEL, Keycloak role mapping, consent exemptions) and SR4 (bridge DB role, client secret from env only, nothing personal in logs) | Opus | Findings fixed | — |
| 2.20 | Docs: OPEN_FOUNDRY.md (patches 1–5, pin, run mode, spike table); ADR-16 (D1–D10, Gate 2 rewording); API.md (webhook contract to `actions/`, bulk endpoint); RUNBOOK "open-foundry"; BUILD_PLAN Gate 2 wording | Opus (ADR), Sonnet (docs) | Docs | — |
| 2.21 | Gate 2 verification, evidence attached by hand (ADR-9); if any item fails, the fallback ADR | Opus | Gate evidence in RUNBOOK | `make gate2` green |

## Gate 2

Each item is a test in `tests/gate2/`, in production mode, through `api-gateway :4000` with real
Keycloak tokens.

| Gate item | Test | Passes when |
| --- | --- | --- |
| A user without `ap_clerk` is refused `HoldInvoice` | `test_openfoundry_hold_refused_without_role_fga` (buyer, analyst, admin, nobody) | Permission error; invoice version unchanged; mock-actions got 0 calls; a denied audit row exists |
| CEL refusal on its own | `test_openfoundry_hold_refused_by_cel_when_fga_allows` (FGA tuple but no `ap_clerk` claim) | `PRECONDITION_FAILED`; no change; 0 calls |
| Hold on a PAID invoice is refused | `test_openfoundry_hold_paid_invoice_refused` (+ already held, return, empty reason) | `PRECONDITION_FAILED` with the manifest message; version unchanged; 0 calls; denied audit row (if D9) |
| A valid hold creates a version and an audit entry | `test_openfoundry_hold_creates_version_and_audit` | Version +1; `onHold` is boolean `true` (patch 2); `holdComment` = reason; audit record has actor, action id, before and after |
| The webhook carries the real invoice name (D3) | `test_openfoundry_hold_webhook_reaches_actions_with_real_name` | Exactly 1 POST to `/actions/HoldInvoice`; `erp_name` = `ACC-PINV-2018-00042`; `of_action_id` = the audit action id; bearer = `ACTIONS_TOKEN`; the strings `invoice.erpName` or `${` appear nowhere |
| Refusal by the action service rolls back | `test_openfoundry_hold_rolled_back_when_actions_refuses` | Mock answers 409 → 1 call (no retry on 4xx); invoice back to `onHold == false` |
| Template safety (SR1 regression) | `test_openfoundry_reason_with_env_template_stays_literal` | A reason of `${ACTIONS_TOKEN}` arrives literally |
| Release, raise, approve and query refusals | `test_openfoundry_release_*`, `..._raise_po_*`, `..._approve_po_self_refused`, `..._supplier_query_*` | Each role and precondition refusal in the action table holds |
| 10,000 rows in under 60 s | `test_openfoundry_bridge_10k_under_60s` | Fresh tenant, `make bridge` on the 10k fixture < 60 s wall clock (including links and FGA tuples); reconciliation clean; second run = 0 creates, 0 updates |
| Consent | `test_openfoundry_invoice_readable_without_consent_employee_gated` | Invoice unredacted; Employee redacted without consent |

Also: `make lint`, `make test-py` (coverage ≥ 85%) and `make smoke` green, and the fork's unit tests
green on `ct-patches`.

**Fallback ADR trigger** (OPEN_FOUNDRY.md "Fallback"): stop and write ADR-17 "open-foundry as
ontology/API only; actions run fully in `actions/`" if, after the patches and one round of fixes:
(a) an FGA or CEL refusal is not enforced in production mode, or can be bypassed; (b) a valid hold
does not produce a version and an audit entry; (c) the webhook cannot carry resolved values without
an open SR1 blocker; or (d) the 10k load takes more than 120 s. Between 60 and 120 s, tune the batch
size; if still over 60 s, shrink the operational slice per ADR-6 and record it in ADR-16 rather than
falling back.

## Out of scope for Phase 2

- The real `actions/` service: outbox, ERPNext idempotency, `ct_hooks`, the hash-chained audit, undo
  execution, value-limit and second-approver checks (Phase 5).
- Any write to ERPNext; ERPNext → `ont` sync.
- BPI data in `ont` (Phase 3).
- Workbench and assistant use of the actions (Phases 6–7).
- A larger CI runner for the foundry tests (ADR-9).
- Offering the patches upstream: PRs are prepared but not opened without the owner.

## Risks

| Risk | Mitigation |
| --- | --- |
| The pin change is refused, or Gate 2 is not green, so patched code cannot run in production | D1 asked up front; pin returns to `a34d944` if the gate fails; patches stay on the fork branch |
| Patch 4 changes the SPI of a pre-1.0 platform and makes upstream merges harder | One route file plus one SPI method; offered upstream; SPI contract tested on the memory and Postgres providers |
| `createObject` may not keep a given id (checked in 2.1) | Fallback: a `ctKey @unique @indexed` property, with lookups by it in the upsert |
| CEL cannot express value limits (F7) | Documented; enforced again by `actions/` in Phase 5; Gate 5 tests it |
| Memory: foundry, core and erp together go past 12 GB | Phase 2 runs `make up-foundry` only (core + foundry); ERPNext stays down |
| Haiku-written security code (patch 1, patch 4, FGA model) | Opus writes the test spec; SR1 mandatory; SR2–SR4 run before the pin moves and before the gate |
| Docker Desktop not running (seen 9 Dec) | Start it before 2.1; `make up-foundry` and the smoke tests confirm |

## Open questions for the owner

1. **D1 (rule 10):** move the `platform/open-foundry` pin from `a34d944` (v0.4.1) to fork tag
   `v0.4.1-ct.1` on `ct-patches`, after the patch reviews pass?
2. **D2:** add patch 4, a bulk upsert endpoint limited to the bridge's service account?
3. **D3:** reword the Gate 2 webhook item per ADR-7 (reaches `actions/` with the real name; the
   ERPNext leg is tested in Gate 5)?
4. **D4:** create the `ont` tables, the property catalog and a read-only bridge role now (migration
   0006, ADR-16), filled with a seeded 10k fixture in Phase 2?
5. **D5:** server settings only in URL and headers, never in the body; no params or object fields in
   the URL?
6. **D6:** `admin` refused every business action?
7. **D7:** every type except Employee and Email skips the consent check via a pack-level setting?
8. **D8:** over €10,000, a named second approver different from the releaser in Phase 2; the real
   two-person check in Phase 5?
9. **D9:** add patch 5, so precondition refusals are audited?
10. **D10:** Keycloak test users, one per role, with random passwords that `make env` writes to `.env`?
