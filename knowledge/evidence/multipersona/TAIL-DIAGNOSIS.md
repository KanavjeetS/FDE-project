# Investigating the synchronized warm SQL tail

The original measurement is preserved in full. All four high-latency responses
were the same concurrent supplier-11 batch (128.91–139.48 ms), spanning buyer,
two finance managers and denied user. This was not a role-specific error.

Two additional trace-only observations were made on the same workload (all 256
gold replies, cache and audit controls pass in each). The [trace protocol](trace-protocol.json)
predeclared request-stage, pool, audit-insert, CPU and sampled local SQL wait
telemetry. No application logic or connection strategy was changed. Instrumentation
itself changes timings; neither traced run supersedes the original.

| Native run | Concurrent warm lookup p95 | Concurrent warm SQL p95 |
|---|---:|---:|
| Original | 25.297 ms | 139.392 ms |
| [Instrumented, first](trace-cb6047a.json) | 79.536 ms | 30.047 ms |
| [Observer freshness fix](trace-13ba4c5.json) | 39.093 ms | 112.136 ms |

The first trace's 230 SQL wait snapshots were all empty and the polling connection
held a transaction. Only the observer was corrected to autocommit for the second
run, to avoid a stale statistics snapshot. The second trace captured 236 samples,
36 nonempty, including running (30), Client (3), IO (2) and LWLock (1). Cgroup
CPU counters were unavailable in both runs.

In the first trace, the synchronized spike moved to warm lookup supplier 13:
72.74–86.76 ms across the four users; cache-stage time 2.70–13.53 ms, no reader
pool queue or wait, actual audit writer duration 20.43–25.59 ms. In the corrected
trace, the four warm SQL supplier-10 calls took 111.62–112.28 ms; cache-stage
time 7.51–8.52 ms, zero pool queue/wait, pre-audit server latency 94.70–103.48 ms,
audit insertion duration 14.13–24.52 ms. Only three PG samples occurred during
that specific burst (all empty); the process accumulated 139.20 ms CPU time over
112.75 ms wall time. Across the corrected full workload, actual audit write
median was 16.27 ms and maximum 113.32 ms.

**Decision:** the slow batch has a real, repeatable shared component not fully
explained by cache reads, reader pool wait or the specific SQL query. The
pre-audit server time shows a large unaccounted interval. These observations
cannot distinguish request scheduling, shared HTTP/SDK transport, or transient
host effects and do not establish the effect of audit-write latency on individual
client response paths. Sampled absence of DB waits does not rule out transient
locks. Do not remove durable audit writes, loosen permissions or change timeout/
pool defaults based on this evidence. Investigate with a representative quiet
staging environment and instrument transport-to-tool entry and thread scheduling,
then rerun the original full-corpus acceptance workload. Concurrent warm SQL
latency remains an open production-readiness gap.
