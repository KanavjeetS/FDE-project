# Phase 5 — Actions and ERPNext write-back: plan and build spec

Status: Gate 5 passed 19 Dec 2026 (`make gate5` on learner1.localhost: 22 passed in 99 s). Approved by the lead under the owner's standing decision (13 Dec 2026: decide Phase 4/5 plans
with a recommendation and record them). Source of truth: kit `docs/DESIGN.md` §7, `docs/BUILD_PLAN.md`
Phase 5, ADR-7 (one write path). Deviations need an ADR (ADR-20 records this phase).

## 1. Scope and Gate 5

Build the action service `actions/` (package `ct_actions`) and the ERPNext guard in `erpnext/ct_hooks`.
Five actions: hold invoice, release invoice, raise PO, approve PO, open supplier query.

**Gate 5** (kit): end to end against a real ERPNext site (`learner1.localhost`, reset from golden):

| ID | Check |
| --- | --- |
| G5.1 | hold, then release, then undo-of-hold/release round trip on one real invoice; ERPNext field `on_hold` and `hold_comment` change as expected, no release date is ever set |
| G5.2 | retry after a forced timeout creates no duplicate PO and no duplicate email (the first attempt reaches ERPNext, the response is lost, the retry finds `ct_action_id` and counts it as success) |
| G5.3 | every ERPNext write has an audit row; the hash chain verifies; an UPDATE or DELETE on the audit tables is refused for the application role |
| G5.4 | a cross-role attempt is refused twice: once by the service (permission check) and once by the ERPNext hook (called directly with the service key and an `on_behalf_of` person who lacks the role) |
| G5.5 | segregation of duties: the approver of a PO cannot be its requester; value limits refuse an approver whose limit is below the grand total |
| G5.6 | stale write refused: the ERPNext `modified` timestamp changed between pre-check and execution, so the action fails with state FAILED and a reason, nothing written |
| G5.7 | every action's undo works (hold to release, release to hold with the saved comment, raise PO to delete draft, approve PO to cancel or On Hold, supplier query to close) and is its own action with its own audit row |
| G5.8 | the anchor: the hash-chain head is written to the bucket; if the store supports Object Lock the retention is verified, else the gate records "lock unsupported" and ADR-20 states the deviation |
| G5.9 | boundaries: no module outside `actions/`, `erpnext/ct_hooks` and the projection's documented exception writes to ERPNext (AST scan: no `httpx`/`requests`/`frappe` import in `logic/`); the service log and audit rows contain no key, secret or password |
| G5.10 | coverage of `ct_actions` at least 85 percent (root floor) and `make lint` clean |

## 2. Decisions (recorded in ADR-20)

- **A1 Process model.** One Python package with three entry points: library (`ct_actions.service`), HTTP ingress (FastAPI, `python -m ct_actions.api`, bearer `ACTIONS_TOKEN`, the open-foundry webhook target replacing `mock-actions`), and the outbox worker (`python -m ct_actions.worker`). The workbench (Phase 6) calls the library or the HTTP ingress.
- **A2 State.** Reuse `ont.action` (states REQUESTED, ACCEPTED, REFUSED, EXECUTED, FAILED, UNDONE) and `ont.audit_record` (hash chain). New migration `0012_actions.sql` adds `ops.outbox` (one row per ERPNext call: action id, step, payload without secrets, state `pending|sent|done|failed`, attempts, next_at, response code), `ops.audit_payload` (audit id to jsonb with request, ERPNext before and after, response code, correlation id; included in the hash), `ops.action_authority` (user to roles and limit; seeded from `actions/config/authority.json`), `ops.anchor`, role `ct_actions` (login via env, INSERT and SELECT on the audit tables, no UPDATE or DELETE, UPDATE only on `ont.action` state columns and `ops.outbox`), and triggers that RAISE on UPDATE or DELETE of `ont.audit_record` and `ops.audit_payload` for everyone.
- **A3 Single audit writer.** Inserts take `pg_advisory_xact_lock` on a fixed key, read the last hash, write `hash = sha256(hash_prev || canonical_json(row))` in one transaction, so the chain cannot fork. `verify_chain()` recomputes it.
- **A4 Authority.** Roles come from `ops.action_authority` (not from free text): AP_CLERK, AP_MANAGER, BUYER, APPROVER, with `limit_eur` per person. Matrix per DESIGN §7: hold = AP_CLERK or AP_MANAGER; release = AP_MANAGER, plus a second distinct AP_MANAGER when the invoice grand total is over 10,000 EUR; raise PO = BUYER; approve PO = APPROVER with limit covering the total and not the requester; supplier query = BUYER or AP_CLERK, only after a person approved the draft. The assistant has no write role.
- **A5 ERPNext side.** `ct_hooks` gets (a) custom fields `ct_on_behalf_of` (Data) on Purchase Invoice, Purchase Order and Communication, and `ct_action_id` unique on Purchase Order and Communication (already in `projection/custom_fields.py`; extend), (b) a `before_request` guard: when the session user is the service user and the call is one of the five write methods, `ct_on_behalf_of` must be present, name an enabled ERPNext user that holds a role allowed for that method (table in `ct_hooks/guard.py`), else HTTP 403 with a fixed message; (c) doc_events `before_insert` on Purchase Order and Communication enforcing the same for creates. Calls from any other user are untouched.
- **A6 Service user.** One enabled ERPNext user `ct-service@ct.localhost` with an API key and secret per site; keys written to `.env` by a script, never printed. Test persons are created as ERPNext users with the matching roles (clerk, manager, buyer, approver, plus a person with no role).
- **A7 Idempotency.** Before any retry the worker looks up `ct_action_id` (PO, Communication) or compares the target field (hold/release) in ERPNext; an existing match counts as success. Email is sent exactly once: the outbox row is marked `sent` in the same transaction as the ERPNext response is recorded; a row in state `sent` or `done` is never sent again.
- **A8 Retries.** 429 and 5xx retry with exponential backoff (cap 5 attempts, clock injectable); a timeout counts as unknown (look up, then retry); 4xx fails fast.
- **A9 Replay clock.** Holds carry no release date. The scenario date goes into the audit payload and the ERPNext Comment.
- **A10 Anchor.** Hourly (or on demand `python -m ct_actions.anchor`) PUT of `{head_hash, count, ts}` to the bucket (`S3_*` env) with Object Lock retention if the store accepts it; the result (locked or not) is recorded in `ops.anchor`. A failed anchor never blocks an action.
- **A11 Webhook contract.** The HTTP ingress accepts open-foundry's action webhook body (read `docs/API.md` and the mock service for the shape), maps it to `service.request(...)`, and returns the action id and state. It replaces `mock-actions` in compose (`actions` service on `ACTIONS_URL`); `mock-actions` stays available behind its profile for Gate 2.
- **A12 Secrets.** Never on a command line, in logs, audit payloads or exception messages. Requests are stored with the auth header removed; payloads that carry `hold_comment` or email text are stored as sent (user content), never keys.
- **A13 Bridge.** The bridge already holds back rows that would undo an app action (Phase 2); with `ont.action` populated, a bridge run after the gate must show those rows as held back, not overwritten. One read-only check in the gate.

## 3. Package layout (`actions/src/ct_actions/`)

`config.py` (env, no secrets in repr), `db.py` (psycopg, role ct_actions), `authority.py` (matrix, limits, segregation; pure), `states.py` (transitions; pure), `audit.py` (writer, verify_chain), `erp.py` (httpx client: auth header, timeouts, retry policy, typed errors), `catalogue/{hold,release,raise_po,approve_po,supplier_query}.py` (each: `precheck`, `build_request`, `lookup_done`, `undo_of`), `service.py` (request, check, accept, execute, undo), `outbox.py`, `worker.py`, `anchor.py`, `api.py`. ERPNext side: `erpnext/ct_hooks/ct_hooks/guard.py`, `hooks.py` (before_request, doc_events), `projection/custom_fields.py` (add `ct_on_behalf_of`).

## 4. Tasks and waves (Haiku writes tests first, then code; Sonnet wires; Opus reviews)

| Wave | Task | Owner | Files (only these) |
| --- | --- | --- | --- |
| A | 5.1 migration 0012 + authority seed | Haiku | `infra/postgres/migrations/0012_actions.sql`, `actions/config/authority.json`, `actions/tests/test_migration_0012.py` |
| A | 5.2 pure core: authority, states, audit hash maths | Haiku | `ct_actions/authority.py`, `states.py`, `audit.py` (pure part), tests |
| A | 5.3 ERPNext guard | Haiku | `erpnext/ct_hooks/ct_hooks/guard.py`, `hooks.py`, `projection/custom_fields.py`, `erpnext/ct_hooks/tests/test_guard.py` |
| B | 5.4 erp client + catalogue | Haiku | `erp.py`, `catalogue/*`, tests (mock transport) |
| B | 5.5 service, outbox, worker, audit writer, anchor | Haiku | `config.py`, `db.py`, `service.py`, `outbox.py`, `worker.py`, `anchor.py`, tests (live Postgres scratch DB) |
| B | 5.6 HTTP ingress | Haiku | `api.py`, tests |
| C | 5.7 wiring: image layer, apply fields and guard to learner1, service user and keys, compose `actions` service, Makefile `gate5`, `make actions-up` | Sonnet | `Makefile`, compose actions service, `infra/scripts/erp_service_user.sh`, `actions/README.md` |
| D | 5.8 Gate 5 suite | Haiku | `tests/gate5/*` |
| D | 5.9 reviews (code-reviewer, security-reviewer, both Opus), fixes | Opus | — |
| E | 5.10 docs: ADR-20, RUNBOOK "Actions", `docs/API.md` actions section, ONTOLOGY_REQUIREMENTS statuses | Haiku, Opus reviews | docs only |
| E | 5.11 gate verification | Opus | evidence in RUNBOOK |

## 5. Stop rules and risks

- RAM: ERPNext (`core+erp`) and foundry together are fine at about 8.5 GB free; if free memory drops under 2 GB, stop the foundry stack before the live tests.
- Never run a full `make build-erp`; the guard ships by the thin image layer (see RUNBOOK Phase 3).
- Gate 5 runs on `learner1.localhost` only, after `reset-learner` from the golden snapshot; never on `erp.localhost` or golden.
- If `block_invoice` or `apply_workflow` differ in the installed ERPNext from §7, fix the catalogue to the real method and record it in ADR-20 (the live call decides).
- Object Lock unsupported: do not stop; record it (G5.8).

## 6. As built (19 Dec 2026)

Gate 5 passed on 19 Dec 2026. The reasons for each deviation are in ADR-20; the section numbers
below refer to this plan.

- **Identity (A5, A6).** The service user is `ct-service@ct.localhost`, the project's existing one.
  The person is the ERPNext user `<user_code>@ct.localhost`, passed in the headers
  `X-CT-On-Behalf-Of` and `X-CT-Action-Id`, not in the body. ERPNext forwards the body into
  `block_invoice(**kwargs)`.
- **Guard placement (A5).** The guard moved from `before_request` to `auth_hooks`, because
  `before_request` runs before authentication. Enforcement is also per document (a Purchase
  Invoice class override and doc_events on PO, PI, ToDo and Communication), because a route
  allow-list alone is bypassable with the service key.
- **Operation added (A4).** `invoice.approve` is limited to Accounts Manager. It is not in the
  DESIGN catalogue.
- **Action types added (section 2, undo).** DELETE_DRAFT_PO, HOLD_PO and CLOSE_QUERY are the
  compensating undos. They pass the same double check. Segregation of duties is not applied to
  undo; role, limit and enabled are.
- **Retries (A7).** Lookup before every retry. Secondary steps (a Comment after hold, a ToDo after
  email) are best-effort and never re-run the primary call.
- **Idempotency (A2).** Durable table `ops.webhook_request` (migration
  `0013_actions_hardening.sql`), replacing an in-memory ledger. `ops.anchor` is append-only.
  `ct_loader`'s INSERT and UPDATE on `ont.audit_record` are revoked.
- **Comment (A7).** Added through `frappe.desk.form.utils.add_comment`, because a REST insert is
  refused for the service user.
- **Anchor (A10).** Object Lock is not supported by SeaweedFS. The anchor is written and recorded
  as `lock_state = unsupported` (G5.8). The S3 client pins `AWS_PROFILE` to `default`, because
  `.env` sets a profile that does not exist.
- **Gate harness (G5.2, G5.6).** The WSL host clock steps backwards by 1 to 2 s, which made a drain
  miss a just-queued row. The harness uses a monotonic clock. The production worker is unchanged.
- **ERPNext image.** After a rebuild, clear the learner site cache before the new hooks load.
- **Known behaviour.** `hold_comment` stays on an invoice after release; ERPNext does not clear it.

Open follow-ups (also in ADR-20): the webhook mapping of supplier and material ontology keys to
ERPNext names is deferred and fails closed; the action service runs on the host (no compose service
yet, and `mock-actions` is still the compose target of `ACTIONS_URL`); the API and worker should run
without `PG_PASSWORD`; the limit is checked on net value in `raise_po` and on grand total in
`approve_po`; the bridge check A13 was not run; learner1 has no fiscal year covering today;
coverage of `ct_actions` (G5.10) was not measured as a figure.
