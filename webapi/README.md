# webapi

Backend-for-frontend for the workbench. Package: `ct_webapi`. Built in Phase 6 (see `docs/phases/PHASE_6_PLAN.md`).
Run on the host with `make webapi` (127.0.0.1:${WEBAPI_PORT:-8090}).

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `WEBAPI_COOKIE_SECURE` | `0` | `1` adds the `Secure` attribute to the session cookie. Keep `0` for local `http` (a browser drops a Secure cookie over plain http); set `1` whenever the UI is served over https. Any other value refuses to start, naming the variable. |

## Limits

- Request body: 16 KB at most (413 `PAYLOAD_TOO_LARGE`).
- Each text parameter of an action: 2,000 characters at most (422 `INVALID_REQUEST`, `field: params`).
- Pre-check (`POST /api/actions/precheck`), per session, and sign-in (`POST /api/session`), per client address: 5 a second, burst 10 (429 `RATE_LIMITED`). In memory, reset on restart.
- Live updates (`GET /api/events`): 2 open streams per session and 50 in total (429 `TOO_MANY_STREAMS`). A stream ends when its session cookie expires.

## Actions

- The browser never names the person whose authority the action service checks: `second_approver_id` (ReleaseInvoice), `approver_id` (RaisePurchaseOrder) and `draft_approved_by` (OpenSupplierQuery) are refused with 422 `INVALID_REQUEST` (`field: params.<name>`), even when null. The BFF sends None for them.
- A release above 10,000.00 EUR therefore refuses with the service's `second_approver_missing` reason until a server-side caller supplies a second approver.
- Each action write (webhook, triage, clock) carries an `Idempotency-Key`. The BFF makes a fresh key (`wb-<uuid4>`) per request, so the action service answers a repeated delivery of one request with the first result; a browser that submits the same click again gets a new key and a new action, as before.
- `GET /api/actions/{of_action_id}` answers 404 unless the signed-in user created the action (or is an AP_MANAGER). An approval's creator is its approver.
