# Phase 6 — Workbench: plan and build spec

Status: planned 19 Dec 2026 (Opus). Time box: about 8 hours, parallel Haiku coders, Sonnet wiring,
Opus review and gate. Source of truth: kit `docs/DESIGN.md` §8 (and §7 for actions),
`docs/BUILD_PLAN.md` Phase 6, `docs/EXECUTION_PLAN.md` Phase 6, ADR-6, ADR-7, ADR-19 (L10, L21),
ADR-20. Deviations are recorded in ADR-21 (section 3). Scope is what Gate 6 and DESIGN §8 need,
nothing more.

## 1. Goal

An AP analyst opens the workbench in a browser, sees the exception inbox (grouped per PO, priority
ranked, live over SSE), opens an exception in a drawer, triages it, holds its invoice and releases
it again. Every write reaches Postgres or ERPNext only through the action service `actions/`. The
supplier, PO and admin pages show the data DESIGN §8 lists. The app meets WCAG 2.1 AA.

## 2. Gate 6

All checks run with `make gate6` (Sonnet wires it in task 6.11). It: optionally resets learner1
from golden (`CT_GATE6_RESET=1`), runs `make gate5-setup`, starts `actions-api`, `actions-worker`,
`webapi` and `vite preview` on the host, runs the checks below, stops what it started, and writes
evidence to `data/work/gate6/` (screenshots, Playwright HTML report, `perf.json`).

| ID | Check | Exact command (inside `make gate6`) |
| --- | --- | --- |
| G6.1 | Playwright e2e on learner1: `mia.manager` signs in; the inbox shows; she opens the PO group and the exception picked by `pick_target`; **assigns it to herself** (triage); the Hold button shows its pre-check as passing; she holds with a reason; the action reaches EXECUTED; the Release button's pre-check now passes; she releases with an override reason; EXECUTED. A screenshot is attached at each step | `cd web && corepack pnpm@9.15.4 exec playwright test e2e/gate6-triage-hold-release.spec.ts` |
| G6.2 | After G6.1, ERPNext agrees: the invoice is `on_hold = 0`, it has two Control Tower Comments, both actions and the triage action have audit rows, and `verify_chain()` passes | `uv run pytest -q --tb=short tests/gate6/test_gate6_after_e2e.py` |
| G6.3 | Read API p95 < 300 ms for `GET /api/inbox?limit=50` (200 requests, 10 warm-up, first page and 5 cursor pages) with at least 10,000 open exceptions in the database (count asserted and recorded) | `uv run python -m tests.gate6.perf_inbox --requests 200 --out data/work/gate6/perf.json` |
| G6.4 | Browser p95 < 1 s: 30 fresh page loads of `/inbox`, time from navigation start to the first group row visible, same database | `cd web && corepack pnpm@9.15.4 exec playwright test e2e/gate6-perf.spec.ts` |
| G6.5 | Accessibility: axe-core (`@axe-core/playwright`, tags wcag2a, wcag2aa, wcag21a, wcag21aa) on login, inbox, drawer open, supplier, PO and admin pages: 0 serious or critical violations; the drawer is fully keyboard operable (Tab cycle stays inside, Esc closes, focus returns to the opener) | `cd web && corepack pnpm@9.15.4 exec playwright test e2e/gate6-a11y.spec.ts` |
| G6.6 | Boundaries: role `ct_web` has no INSERT, UPDATE, DELETE or TRUNCATE on any table and nothing on `trainer`, `raw`, `stg`; an AST and text scan finds no SQL DML, no `ERP_URL`, no `/api/resource` and no `frappe` in `webapi/`; the browser bundle contains no `ACTIONS_TOKEN` value or ERPNext key | `uv run pytest -q --tb=short tests/gate6/test_gate6_boundaries.py` |
| G6.7 | Quality: `make lint` clean (ruff, mypy strict, ESLint with jsx-a11y, `tsc` strict); `make test` unit tests green; `ct_webapi` coverage ≥ 85 % and the new `ct_actions` modules ≥ 85 %; Vitest green | `make lint && make test-py && make test-web` |

Pass rule: all seven green in one `make gate6` run plus G6.7. Evidence (perf numbers, screenshot
paths, axe summary) goes into `docs/RUNBOOK.md` "Workbench" and ADR-21 "Measured".

## 3. Decisions (record as ADR-21)

- **W1 Read API.** A new FastAPI package `webapi/` (`ct_webapi`, Python 3.12, uv workspace
  member) over Postgres, as DESIGN §8 says ("React over a FastAPI read API"). Not open-foundry
  GraphQL: open-foundry holds only the operational slice (ADR-6) and not the 10,000-exception
  inbox, the features or the audit chain. It is a backend-for-frontend: the browser only talks to
  `/api/*` on the BFF.
- **W2 Read-only database role.** The BFF logs in as `ct_app` and runs every request under
  `SET ROLE ct_web` (new NOLOGIN role, migration `0014_workbench.sql`): SELECT only, on `ont.*`,
  `feat.*`, `ops.inbox_po`, `ops.exception_detail`, `ops.exception_event`, `ops.exception_triage`,
  `ops.clock`, `ops.logic_run`, `ops.webhook_request`, `ops.action_authority` (user_code, roles,
  limit_eur, enabled), `ont.audit_record`, `ops.audit_payload`. Nothing on `trainer`, `raw`, `stg`.
  `ct_app` gets `ct_web WITH INHERIT FALSE, SET TRUE` (ADR-15 pattern).
- **W3 One write path (ADR-7).** The BFF writes nothing itself. Hold and release go to the action
  service webhook (`POST {ACTIONS_URL}/actions/{Type}`, contract v1, bearer from the BFF's
  environment, never sent to the browser). `actor_id` is always the session user, never a body
  field from the browser. `of_action_id` = `wb-<uuid4>`, sent also as `Idempotency-Key`.
  `erp_name` is resolved by the BFF from `ont.external_id` (system `erpnext`).
- **W4 Triage and clock go through the action service too.** New action-service endpoints
  (task 6.1): `POST /triage` (assign, snooze, dismiss) and `POST /clock` (freeze, advance). Each is
  an `ont.action` row (types `TRIAGE_ASSIGN`, `TRIAGE_SNOOZE`, `TRIAGE_DISMISS`, `CLOCK_SET`,
  state EXECUTED at once, no outbox, no ERPNext call) with an audit row from the single audit
  writer. Triage updates `ont.exception.status` (ASSIGNED, SNOOZED, DISMISSED) and upserts
  `ops.exception_triage` (exception_id PK, owner, snoozed_until, dismiss_label, note,
  last_action_id, updated_at). Dismiss needs a label from `WITHIN_TOLERANCE`,
  `KNOWN_SUPPLIER_PRACTICE`, `DATA_ERROR` (DESIGN §8: labels measure precision). The engine
  already leaves DISMISSED alone and keeps ASSIGNED and SNOOZED while firing (ADR-19 L10).
  Permission: triage needs any of AP_CLERK, AP_MANAGER, BUYER; clock needs a user listed in
  `CT_CLOCK_ADMINS` (env, default `mia.manager`).
- **W5 Pre-check before the click.** New action-service endpoint
  `POST /actions/{Type}/precheck` (same body as the webhook, `of_action_id` optional): runs
  `service.evaluate` (authority, then the catalogue pre-check with a fresh ERPNext read), writes
  nothing, returns `{"ok": bool, "reason_code": str, "message": str}`. The BFF proxies it as
  `POST /api/actions/precheck`. Every action button shows the result and the reason when refused.
  Raise PO, approve PO and supplier query stay fail-closed as shipped in Phase 5 (ADR-20 follow-ups);
  their buttons show the refusal reason and stay disabled.
- **W6 Identity.** Dev sign-in for the local stack: the user picks a person from
  `ops.action_authority` (enabled users); the BFF sets a signed, HttpOnly, SameSite=Strict session
  cookie (HMAC-SHA256 with `WEBAPI_SESSION_SECRET`, 8 h expiry). Only when `WEBAPI_AUTH=dev`; any
  other value refuses to start in this phase. The BFF binds to 127.0.0.1. Roles and limits come
  from `ops.action_authority`; the BFF uses them only to shape the UI, the action service and the
  ERPNext guard decide. Keycloak OIDC is deferred (section 8). Mutating `/api` calls require the
  header `X-CT-CSRF` equal to the session's CSRF token (double submit).
- **W7 Inbox performance.** Groups come from the materialized view `ops.inbox_po` (refreshed on
  each logic run, ADR-19) with keyset paging on `(group_priority DESC, po_id)` using
  `inbox_po_rank_idx`, page size 50, filters by rule and severity. Supplier name and risk band join
  for the 50 rows only (latest `feat.supplier_risk.as_of`). `total_groups` is `count(*)` of the
  view. Group counts change at the next tick; the exception list inside a group reads
  `ont.exception.status` live, so a triaged row moves at once.
- **W8 Live updates.** `GET /api/events` (SSE). The BFF polls once a second for `ops.clock`
  (as_of, updated_at), the latest finished `ops.logic_run` and `max(ops.exception_triage.updated_at)`,
  and sends `tick` and `inbox` events, plus a heartbeat comment every 15 s. Action state is read by
  `GET /api/actions/{of_action_id}` (polled by the UI every second, up to 60 s). No LISTEN/NOTIFY.
- **W9 Front end.** Vite 6 + React 19 + TypeScript strict, `react-router-dom` 7, plain `fetch`
  with a typed client, no state library. ESLint adds `eslint-plugin-jsx-a11y`. Playwright adds
  `@axe-core/playwright`. Vite dev and preview proxy `/api` to the BFF (`WEBAPI_URL`, default
  `http://127.0.0.1:8090`).
- **W10 Accessibility rules** (all pages): landmarks (header, nav, main), skip link, one h1 per
  page, visible focus ring, text contrast ≥ 4.5:1, risk and severity shown as text plus colour,
  tables with `<th scope>` and a caption, the drawer is `role="dialog"` `aria-modal` with a focus
  trap, SSE changes announced in one `aria-live="polite"` region, forms with labels and
  error text linked by `aria-describedby`.

## 4. Package layout

```
webapi/pyproject.toml                 ct-webapi; deps fastapi, uvicorn, psycopg[binary,pool], httpx
webapi/src/ct_webapi/
  config.py      env: PG_* (ct_app login as ct_actions/config.py does), CT_ORG_ID, ACTIONS_URL,
                 ACTIONS_TOKEN, WEBAPI_AUTH, WEBAPI_SESSION_SECRET, ERP_PUBLIC_URL, CT_CLOCK_ADMINS;
                 no secret in repr
  db.py          psycopg_pool; every connection runs SET ROLE ct_web; statement_timeout 5 s
  auth.py        sign/verify cookie, CSRF, SessionUser(user_code, roles, limit_eur)
  deps.py        get_conn(), current_user(), require_csrf()  (FastAPI dependencies)
  routes/session.py  inbox.py  exceptions.py  events.py  suppliers.py  purchase_orders.py
         admin.py  actions.py      (each exposes `router: APIRouter`)
  app.py         create_app(): includes every router under /api   (task 6.11)
  __main__.py    uvicorn on 127.0.0.1:${WEBAPI_PORT:-8090}         (task 6.11)
webapi/tests/    one test file per module; routes tested with dependency overrides and a fake conn
web/src/api/{client.ts,types.ts}  web/src/components/{Layout,ActionButton,StatusBadge,...}.tsx
web/src/pages/{Login,Inbox,Supplier,PurchaseOrder,Admin}/   web/src/components/ExceptionDrawer/
web/e2e/gate6-*.spec.ts   tests/gate6/*.py
```

**BFF API (the contract every task codes against; JSON, money as strings, times ISO-8601 UTC).**

| Method and path | Returns |
| --- | --- |
| `GET /api/users` | enabled persons `[{user_code, roles}]` (dev sign-in list) |
| `POST /api/session` `{user_code}` / `GET` / `DELETE` | `{user_code, roles, limit_eur, csrf}`; cookie `ct_session` |
| `GET /api/inbox?limit&cursor&rule&severity` | `{as_of, total_groups, groups:[{po_id, supplier:{id,name,risk_band}, n_open, max_severity, value_at_risk_eur, rules, oldest_evidence_at, age_days, owners}], next_cursor}` |
| `GET /api/inbox/{po_id}/exceptions` | `[{id, rule_id, severity, status, value_at_risk_eur, subject_type, subject_key, invoice_id, owner, priority, recommended_action}]` |
| `GET /api/exceptions/{id}` | `{exception, rule:{id, version, reason}, features, feature_classes, evidence, relies_on_synthetic, timeline:[{at, kind, label, source}], recommended:{action, target_type, target_key, erp_name}, actions:[{id, type, state, requester, at}]}` |
| `GET /api/suppliers/{id}` | `{supplier, risk:{score, band, contributions, as_of}, trend:[{as_of, score, band}], legal_entity:{card, ancestors, children}, open_pos, open_invoices, exceptions, emails}` |
| `GET /api/purchase-orders/{id}` | `{po, items, match:[{item_id, material, po_qty, po_value, gr_qty, gr_value, inv_qty, inv_value, status}], process:{flow_type, events:[{at, activity, item_id}], reference:[activity], deviations:[{item_id, check_id, evidence}]}, erp_links:[{type, name, url}]}` |
| `GET /api/admin/clock`, `/api/admin/rules`, `/api/admin/audit?cursor` | clock row and last 20 runs; rule ids with versions from the last runs; audit rows with payload and `chain_ok` (AP_MANAGER only, else 403) |
| `POST /api/actions/precheck` `{action_type, target_key, exception_id?, params}` | proxied W5 result |
| `POST /api/actions` `{action_type, target_key, exception_id?, params}` | `{of_action_id, status, reason_code?}` (proxied webhook) |
| `GET /api/actions/{of_action_id}` | `{of_action_id, action_id, state, reason?}` from `ops.webhook_request` + `ont.action` |
| `POST /api/triage` `{exception_id, op, label?, until?, note?}`; `POST /api/admin/clock` `{op, value?}` | proxied W4 result |
| `GET /api/events` | SSE `tick`, `inbox`, heartbeat |

**Fixed accessible names (e2e and a11y tests rely on them).** Inbox table caption
"Exception inbox"; group row button "Open PO {po_id}"; exception row button
"Open exception {id}"; drawer `role=dialog` named "Exception {id}"; buttons "Assign to me",
"Snooze", "Dismiss", "Hold invoice", "Release invoice", "Close"; each action button has a sibling
`role=status` with text starting "Pre-check passed" or "Pre-check refused: {reason}"; textboxes
"Hold reason", "Override reason", "Dismiss note"; select "Dismiss reason"; action result
`role=status` "Action {state}"; sign-in select "Person" and button "Sign in"; nav links "Inbox",
"Admin"; page h1s "Exception inbox", "Supplier {name}", "Purchase order {id}", "Admin".

## 5. Tasks (all of wave A runs in parallel; no two tasks touch the same file)

Each Haiku task writes tests first, then code, runs its own tests and lint, and stops. It reads the
files named in "Read" and codes to section 4. It does not commit.

| # | Task | Owner | Files it may touch (only these) | Read |
| --- | --- | --- | --- | --- |
| 6.1 | Migration 0014 + action-service triage, clock and precheck endpoints (W2, W4, W5) | Haiku | `infra/postgres/migrations/0014_workbench.sql`, `actions/src/ct_actions/ops_actions.py` (triage, clock), `actions/src/ct_actions/api.py` (add three routes only), `actions/tests/test_ops_actions.py`, `actions/tests/test_api_precheck.py`, `actions/tests/test_migration_0014.py` | `0011`–`0013` migrations, `service.py`, `audit_writer.py`, `api.py`, ADR-19 L10 |
| 6.2 | BFF core: package, config, db pool, auth (cookie, CSRF), deps, session routes | Haiku | `webapi/pyproject.toml`, `webapi/README.md`, `webapi/src/ct_webapi/{__init__,py.typed,config,db,auth,deps}.py`, `webapi/src/ct_webapi/routes/__init__.py`, `webapi/src/ct_webapi/routes/session.py`, `webapi/tests/{conftest,test_config,test_auth,test_session}.py` | `actions/src/ct_actions/config.py`, `db.py`, ADR-15 |
| 6.3 | BFF inbox, exception detail, SSE | Haiku | `webapi/src/ct_webapi/routes/{inbox,exceptions,events}.py`, `webapi/tests/test_{inbox,exceptions,events}.py` | migrations 0006, 0011, 0014 (from 6.1 spec), W7, W8 |
| 6.4 | BFF supplier and PO pages (risk, legal-entity tree by recursive SQL, match grid, process path vs reference, deviations, ERPNext deep links `ERP_PUBLIC_URL/app/<doctype>/<name>`) | Haiku | `webapi/src/ct_webapi/routes/{suppliers,purchase_orders}.py`, `webapi/tests/test_{suppliers,purchase_orders}.py` | 0006, 0011, `logic/src/ct_logic/declare.py` (reference flows, D1–D7) |
| 6.5 | BFF admin reads and action proxy (precheck, submit, state, triage, clock; erp_name lookup; actor from session; bearer from env) | Haiku | `webapi/src/ct_webapi/routes/{admin,actions}.py`, `webapi/tests/test_{admin,actions}.py` (httpx MockTransport) | `docs/API.md` webhook section, `actions/src/ct_actions/audit.py` (`verify_chain`), 0013 |
| 6.6 | Web shell: deps, router, layout, a11y base, typed API client, sign-in page, `ActionButton` (fetches precheck, shows status, confirms, submits, polls state), `StatusBadge`, `useEventStream` hook, live region | Haiku | `web/package.json`, `web/pnpm-lock.yaml`, `web/eslint.config.js`, `web/index.html`, `web/src/{main,App}.tsx`, `web/src/App.test.tsx`, `web/src/styles.css`, `web/src/api/*`, `web/src/components/{Layout,ActionButton,StatusBadge,LiveRegion}.tsx` + tests, `web/src/hooks/useEventStream.ts` + test, `web/src/pages/Login/*` | section 4, W6, W9, W10 |
| 6.7 | Inbox page and exception drawer (paging, filters, group expand, triage controls, hold and release with reason fields, timeline, features table, "Assistant: Phase 7" placeholder) | Haiku | `web/src/pages/Inbox/*`, `web/src/components/ExceptionDrawer/*` | section 4 names; imports from 6.6 paths as specified |
| 6.8 | Supplier and PO pages (risk factor table and trend table, legal-entity nested list with "teaching link" badge, match grid table, process path list with deviations marked in text, ERPNext links, disabled action buttons with reasons) | Haiku | `web/src/pages/Supplier/*`, `web/src/pages/PurchaseOrder/*` | section 4 |
| 6.9 | Admin page (clock show, freeze, advance by N days for clock admins; rule versions table; audit viewer with paging and chain status) | Haiku | `web/src/pages/Admin/*` | section 4 |
| 6.10 | Gate 6 tests: target picker, e2e, perf, a11y, after-e2e checks, boundaries | Haiku | `tests/gate6/{__init__,conftest,pick_target,perf_inbox,test_gate6_after_e2e,test_gate6_boundaries}.py`, `web/e2e/gate6-{triage-hold-release,perf,a11y}.spec.ts`, `web/e2e/global-setup.ts`, `web/e2e/workbench.spec.ts` (delete or update), `web/playwright.config.ts` | `tests/gate5/conftest.py`, `gate5_support.py` (ERPNext reads, candidate invoices) |
| 6.11 | Wiring: workspace member, ruff and mypy paths, `uv.lock`, `app.py` and `__main__.py`, Vite proxy, `.env.example` keys, Makefile targets `webapi`, `web-dev`, `web-preview`, `gate6`, `gate6-perf`, `scripts/gate6.sh` (start, wait for `/health`, run, stop by PID, collect evidence) | Sonnet | `pyproject.toml`, `uv.lock`, `Makefile`, `.env.example`, `web/vite.config.ts`, `webapi/src/ct_webapi/{app,__main__}.py`, `webapi/tests/test_app.py`, `scripts/gate6.sh` | this plan |
| 6.12 | Reviews: code-reviewer, security-reviewer (session, CSRF, proxy, SQL), a11y-architect; fixes go back to the owning task's files | Opus | — | — |
| 6.13 | Docs: ADR-21 (W1–W10, cuts, measured numbers), `docs/API.md` "Workbench read API" (section 4 table) and the three new action-service endpoints, `docs/RUNBOOK.md` "Workbench", `web/README.md`, `docs/ONTOLOGY_REQUIREMENTS.md` statuses | Haiku, Opus reviews | docs only | — |
| 6.14 | Gate run, evidence, plan section 9 "As built" | Opus | this file, RUNBOOK | — |

Waves: **A** = 6.1–6.10 in parallel (about 2.5 h). **B** = 6.11 (about 1 h, may start with A
because its files are disjoint; `app.py` imports the routers by the fixed names). **C** = first
`make gate6`, fix loop (about 2 h). **D** = 6.12 and 6.13 in parallel, then 6.14 (about 1.5 h).

Task details that are easy to get wrong:

- 6.1: `ops.exception_triage` lives in 0014 with grants: `ct_actions` SELECT, INSERT, UPDATE on it,
  UPDATE (status) on `ont.exception`, UPDATE on `ops.clock`; `ct_web` as W2. The precheck route
  must never insert into `ont.action`, `ops.outbox`, `ops.webhook_request` or the audit tables
  (assert in the test with a spy connection). Triage of a RESOLVED or DISMISSED exception is
  refused `EXCEPTION_CLOSED`. Triage writes the action, the audit row, the status and the triage
  row in one transaction. 0014 is idempotent like the earlier migrations.
- 6.3: inbox SQL must use the keyset predicate `(group_priority, po_id) < ($p, $po)` in the
  descending order the index has; never OFFSET. Add `EXPLAIN` in a test comment, not in code.
- 6.5: the proxy copies only the documented fields; it never forwards cookies or browser headers
  to the action service; `ACTIONS_TOKEN` never appears in a response or log. A 409 refusal passes
  back `reason_code`; a 5xx becomes 502 with `reason_code: ACTIONS_UNAVAILABLE`.
- 6.6: `ActionButton` props `{actionType, targetKey, exceptionId?, params, label, confirmText}`;
  re-runs the precheck when params change (debounced 300 ms) and after any action finishes.
- 6.10: `pick_target` picks an open exception (status OPEN) whose `recommended_action` is
  `HoldInvoice`, whose invoice has an `ont.external_id` row for ERPNext, and whose ERPNext invoice is
  submitted, unpaid, not held and grand total ≤ 10,000 EUR (no second approver needed); writes
  `data/work/gate6/target.json`. The e2e finds the group by paging the inbox through the API
  first and then navigates with `?cursor=`, so it does not depend on the group's rank. Clean-up
  releases the invoice if the test fails half way (through the action service, as `mia.manager`).
  Screenshots via `testInfo.attach`. The perf spec runs with `workers: 1`.

## 6. Stop rules

- If `pick_target` finds no candidate on learner1, stop and report: do not plant, edit or
  re-project data to make one. (Expected to exist: planted R1/R3 cases are inside the sample, ADR-2.)
- If G6.3 or G6.4 misses its bound, profile the SQL first (`EXPLAIN ANALYZE`); allowed fixes are an
  index in 0014 or a query change. Do not shrink the data or raise the bound; record the number.
- Never run Gate 6 on `erp.localhost` or golden; learner1 only. Never a full `make build-erp`.
- RAM: core + erp + host processes only; the foundry profile is not needed for Gate 6 and stays down.
- A task that needs a file outside its list stops and asks the lead; no task edits another's files.
- Any change to the Phase 5 action contract other than the three new routes needs Opus approval.
- Never read `.env` or `trainer/answer_key*`; never print the session secret or bearer.

## 7. Owner inputs needed

1. Approve dev sign-in (W6) instead of Keycloak OIDC for this submission. (Recommendation: yes;
   OIDC listed as follow-up.)
2. Allow the one-time download of Playwright's Chromium (`pnpm exec playwright install chromium`,
   about 170 MB from the Playwright CDN) and the new npm packages (`react-router-dom`,
   `eslint-plugin-jsx-a11y`, `@axe-core/playwright`) from the npm registry.
3. Confirm the learner1 golden snapshot exists and the ERP stack can run (Gate 5 ran on 19 Dec).
4. Two new local-only values in `.env` (you add them or let `make env` generate them, never
   printed): `WEBAPI_SESSION_SECRET` (32 random bytes, hex) and `CT_CLOCK_ADMINS` (default
   `mia.manager`). `ACTIONS_TOKEN` is reused.
5. Approve the push to `main` after Gate 6 passes (standing rule: one branch per phase, push
   after local tests).

## 8. Deliberately cut (recorded in ADR-21)

- Keycloak OIDC sign-in and per-user tokens (dev cookie only, W6).
- Actions through open-foundry GraphQL (ADR-7 allows the direct path; FGA/CEL edge not used here).
- Executing raise PO, approve PO and supplier query from the UI (Phase 5 fails them closed; buttons
  show why).
- Rule-version rollback and the embedded Zen decision-table editor (admin shows versions read-only).
- Clock advance does not trigger a logic run; the operator runs `make logic`, and SSE reports the
  new tick when the run finishes.
- Automatic un-snooze on expiry; inbox group counts update only at the next logic run (W7).
- Charts: risk trend and process path are accessible tables and lists, not graphics.
- Assistant panel (placeholder until Phase 7); correspondence is the `ont.email` list only.
- Compose services for `webapi` and `actions` (host processes, as Phase 5 left them); e2e in CI
  (local gate only); mobile layouts; i18n.

## 9. As built

Written 19 Dec 2026 from the repository and the Gate 6 evidence in `data/work/gate6/`. Decisions are
in ADR-21; the contract is `webapi/API_CONTRACT.md`. Gate 6 is **partly run**.

Deviations from the plan above:

- **Migration number.** `0014_workbench.sql` (as planned; the lead fixed 0014, 0015, 0016 for
  Phases 6, 7, 8 in `BUILD_RULES_6_9.md`).
- **Action service port in the gate.** `make gate6` starts the real action service on **8098**
  (`GATE6_ACTIONS_PORT`), because the `mock-actions` container publishes 8099, the port in
  `ACTIONS_URL`. The gate sets `ACTIONS_URL` for the run only.
- **Package manager.** The front end uses pnpm 9.15.4 through `corepack` (not npm), as set in
  `W0_WIRING.md`.
- **New action-service routes** (task 6.1, as planned): `POST /triage`, `POST /clock`,
  `POST /actions/{Type}/precheck`.
- **Browser checks cannot run on this machine.** Chromium needs the system libraries `libnspr4` and
  `libnss3`, which are not installed in WSL, so it exits with code 127. G6.1, G6.2, G6.4 and G6.5 are
  therefore **pending**. G6.2 also fails because it needs the `e2e.json` record that G6.1 writes.
  To close them: install the libraries, then `make gate6`.
- **G6.3 passed.** `GET /api/inbox?limit=50`: p95 **33.73 ms** (bound 300 ms), p50 24.9 ms, 200
  requests, 0 failures, with **345,296 open exceptions** in the database (the plan's floor was
  10,000). Measured, `data/work/gate6/perf.json`.
- **G6.6 passed** (the tests in `tests/gate6/test_gate6_boundaries.py`). G6.7: see evidence.
- Not built, as cut in section 8: Keycloak sign-in, charts, compose services for `webapi` and
  `actions`, e2e in CI, mobile layouts, i18n. Raise PO, approve PO and supplier-query actions stay
  fail-closed (ADR-20).

Gate 6 is not signed off until the four pending checks run green.
