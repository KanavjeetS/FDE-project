# Financial questions through the knowledge service

`ask` supports a deliberately small financial grammar. An unsupported currency,
period, supplier name, conflicting predicate, or operation returns `clarify`
rather than falling back to unrelated passages or a portfolio-wide total. This
is deterministic catalog execution, not unrestricted language understanding.

| Example | Interpretation |
|---|---|
| How many invoices are on hold for vendorID_0042? | Count records; not an amount |
| How many open invoices does vendorID_0042 have? | Count open invoices for that supplier; no unrecognised clauses |
| Average amount of invoices not on hold | Mean face amount among currently unheld invoices, EUR |
| What is the total open invoice value in EUR? | Outstanding amount only, outstanding > 0, not cancelled |
| Average open PO value | Mean order grand total among nonclosed, noncancelled POs |
| Total value of submitted invoices | Gross invoice amount filtered by SUBMITTED |
| How many invoices by status? | Per-status record counts; no scalar grand total |
| Average invoice value in USD last quarter | Clarification; neither FX nor time slices are inferred |

Counts and averages are calculated in SQL over the caller-visible population,
not by counting grouped supplier rows, averaging supplier averages, or summing
the top 50. Empty counts are zero; an undefined average has no scalar value.
Typed scalar evidence includes source view, operation, unit and filters. The
original signed-in scope always reaches the backend. No mutation or conversion
is possible. A final optional `[request-id:<32 hex digits>]` labels one request
without modifying its semantic content. Plain annotations are not discarded.

The local synthetic parity tests exercise the service, catalog, and rendering
using SQLite parameter-marker translation and a scope stub. They do not prove
PostgreSQL row security, live accuracy, or deployed latency.
