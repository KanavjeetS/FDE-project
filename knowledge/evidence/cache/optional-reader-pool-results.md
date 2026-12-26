# Optional reader pool: matched local cache timings

**Decision:** scoped connection reuse is worth considering for this exact-cache workload.
Keep it **off by default**: the measurement is on one local sequential caller, not an
acceptance test for the original full-service Gate 8 or a production rollout.

Tested source: `ca0ef9c0a1f9eac6f56ec622a0960cc06bd9dcfa`.
All arms used one fresh SCRAM-only IPv4 loopback cluster, PostgreSQL 16.2 with pgvector
0.6.2, the same unprivileged application role, deterministic synthetic data, and identical
source. Each trial checked eight principal scopes that share a group; an answer for a
different user was a failure, even on the correct key. The direct arm opened a new
connection per read; the pooled arm reused a single sanitized, role-restricted connection.

| Order | Exact-hit p50 / p95 (ms) | Exact-miss p50 / p95 (ms) |
|---|---:|---:|
| Direct 1 | 6.480 / 8.616 | 6.369 / 8.478 |
| Pool 1 | 0.680 / 0.967 | 0.658 / 0.973 |
| Pool 2 | 0.696 / 1.009 | 0.659 / 0.934 |
| Direct 2 | 6.703 / 10.158 | 6.647 / 10.858 |
| **Direct combined** | **6.582 / 9.453** | **6.515 / 9.321** |
| **Pool combined** | **0.689 / 0.992** | **0.659 / 0.945** |

All 3,840 measured outcomes matched the expected exact hit or miss. Combined rows use
nearest-rank quantiles over individual observations (1,536 hits and 384 misses per strategy),
not averages of per-trial percentiles. Eight startup reads per trial were not timed. All
four arms are included. See the [frozen protocol](pool-abba-protocol.json) and
[raw observations and correctness iterations](pg16-loopback-pool-ca0ef9c.json).
The SQL-only [earlier matched controls](pg16-loopback-a56110c-215558d.json), which did *not*
improve p95, remain separate: their role and tested revisions differed.

The six native pool integration cases include role/state cleanup, rollback after exception
or cancellation, bounded waiting, broken-connection replacement, and a three-request
signed HTTP/DB audit check. The latter is **correctness evidence only**, not HTTP load.
This note supplies no estimate for original-corpus lookup/SQL latency, concurrent HTTP
throughput, production isolation, GPU/model quality, or PG17. For reproduction commands
and operating limits, see [Knowledge interfaces](../../INTERFACES.md).
