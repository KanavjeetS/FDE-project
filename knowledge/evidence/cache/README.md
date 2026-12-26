# Scoped cache benchmark: local and hosted evidence

These trials address **exact-cache correctness and database latency**, not the time a user waits for a complete answer. The same workload compares the baseline against the candidate on each host: eight synthetic scopes, 256 cached answers, 1,536 hit and 384 miss samples per arm across alternating baseline/candidate trials. Percentiles are calculated from the pooled observations in each arm, not averaged percentiles.

| Disposable environment | Baseline hit p95 | Candidate hit p95 | Baseline miss p95 | Candidate miss p95 |
|---|---:|---:|---:|---:|
| PostgreSQL 16.2, pgvector 0.6.2, TCP loopback (candidate `215558d`) | 8.582 ms | 9.134 ms | 8.251 ms | 9.276 ms |
| PostgreSQL 17.12, pgvector 1.0.0, GitHub-hosted Unix socket (candidate `21f363f2`) | 5.601399 ms | 4.340131 ms | 5.602319 ms | 4.240971 ms |

The local tails worsened. The hosted hit and miss tails improved 22.5% and 24.3%; the hosted hit/miss medians moved from 4.510316/4.451909 ms to 3.809504/3.771136 ms. Two hosts, different PostgreSQL versions and connection transports, are not production traffic or a universal speedup. Compare arms *within* each row; do not pool across machines. No paid API, customer data or remote ERP was used.

- [Hosted workflow and artifacts, run 52008281334](https://github.com/KanavjeetS/FDE-project/actions/runs/52008281334): two restricted-role RLS/invalidation/concurrency tests and four benchmark invocations passed.
- [Full local four-trial receipt](pg16-loopback-a56110c-215558d.json). See the workflow, its sample-count checker, and the raw hosted receipts to reproduce the comparison.
- [Historical full HTTP gate](../../../docs/evidence/gate8/bench.md): total, lookup, and exact-cache routes exceeded their p95 budgets. A native cache result is not a re-run of that test and does not close those SLOs.
