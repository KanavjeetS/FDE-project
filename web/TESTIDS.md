# Workbench test ids and accessible names

Stable hooks for Playwright (`web/e2e`) and Vitest. Test ids are set in `web/src/**`. Accessible names
follow `docs/phases/PHASE_6_PLAN.md` section 4. Where a name is built from data, the pattern is shown.

## Test ids

| Test id | Where | Notes |
| --- | --- | --- |
| `live-region` | `LiveRegionProvider` | The one `aria-live="polite"` region for SSE and action announcements. |
| `status-badge` | `StatusBadge` | Default id when no `testId` is passed. |
| `teaching-link-badge` | Supplier legal entity | Shown when the card or a child carries a teaching link. Text: "Teaching link". |
| `login-person` | Sign-in page | `select` for the dev person. Label "Person". |
| `login-submit` | Sign-in page | Button "Sign in". |
| `inbox-table` | Inbox | Table, caption "Exception inbox". |
| `inbox-group-row` | Inbox | One row per PO group. |
| `exception-row` | Inbox | One row per exception inside an expanded group. |
| `inbox-next-page` | Inbox | Button "Next page". |
| `exception-drawer` | Exception drawer | Dialog, name `Exception {id}`. |
| `triage-status` | Exception drawer | `role=status`. Text "Action {state}" after a triage action. |
| `action-{ActionType}` | `ActionButton` | The action button. `{ActionType}` is e.g. `HoldInvoice`, `ReleaseInvoice`, `ApprovePurchaseOrder`, `RaisePurchaseOrder`, `OpenSupplierQuery`. |
| `precheck-{ActionType}` | `ActionButton` | `role=status` sibling of the button. Starts "Pre-check passed" or "Pre-check refused: {reason}". |
| `outcome-{ActionType}` | `ActionButton` | `role=status`. "Action {state}" or "Action REFUSED: {reason}". |
| `risk-factors-table` | Supplier page | Table, caption "Risk factor contributions". |
| `match-grid` | PO page | Table, caption starting "Three-way match". |
| `admin-freeze-clock` | Admin page | Button "Freeze clock". Disabled unless the session is a clock admin. |
| `admin-advance-days` | Admin page | Number input, label "Days to advance", 1 to 3650. |
| `admin-advance-clock` | Admin page | Button "Advance clock". |
| `clock-status` | Admin page | `role=status` with the clock change result. |
| `chain-status` | Admin page | Audit chain badge. "Chain verified" or "Chain check failed at row {n}". |
| `audit-table` | Admin page | Table of audit rows. |

## Accessible names

### Shell and sign-in

- Skip link: "Skip to main content" (goes to `#main`).
- Primary navigation: landmark `nav` named "Primary". Links "Inbox" and "Admin".
- Sign-out button: "Sign out".
- Sign-in page: h1 "P2P Control Tower", h2 "Sign in". Select "Person" (`login-person`). Button "Sign in" (`login-submit`).
- Not found: h1 "Page not found".

### Inbox

- h1 "Exception inbox". Table caption "Exception inbox".
- Filter selects "Rule" and "Severity".
- Group row button "Open PO {po_id}" (sets `aria-expanded`). Link "PO page for {po_id}". Supplier link shows the supplier name, or "No supplier on this PO" when there is none.
- Exception row button "Open exception {id}".
- Buttons "First page" and "Next page" (`inbox-next-page`).

### Exception drawer (dialog named "Exception {id}")

- Buttons "Assign to me", "Snooze", "Dismiss", "Close".
- Fields: "Snooze until" (date), "Dismiss reason" (select: Within tolerance, Known supplier practice, Data error), "Dismiss note" (text), "Hold reason" (text), "Override reason" (text).
- Action buttons "Hold invoice" and "Release invoice". Each is disabled until its reason is typed, and disabled when no invoice is linked.
- Headings: "Rule", "Recommended action", "Triage", "Timeline", "Features", "Evidence", "Actions".
- The "Assistant: Phase 7" placeholder is text only and is not interactive.

### Supplier page

- h1 "Supplier {name}". Tables: "Risk factor contributions", "Risk score by clock date", "Open purchase orders", "Open invoices", "Exceptions for this supplier", "Correspondence with this supplier".
- Button "Open supplier query" (disabled, with the reason as text).

### Purchase order page

- h1 "Purchase order {id}".
- Table caption "Three-way match: purchase order, goods receipt and invoice per item".
- Buttons "Approve PO" and "Raise follow-up PO" (both disabled, with the reason as text).
- ERPNext links: "Open {type} {name} in ERPNext" when a URL exists.

### Admin page

- h1 "Admin". Sections "Replay clock", "Rule versions", "Audit log".
- Field "Days to advance". Buttons "Freeze clock", "Advance clock", "Load older records".
- Error text "This needs the AP_MANAGER role." when the reads return 403.

## Not provided

- `inbox-first-page`: the first-page control is a plain button named "First page" with no test id. Use the accessible name.
