# Authenticated HTTP diagnostic, protocol v1

Before the first run, freeze four **direct, pooled, pooled, direct** invocations on the same host, without concurrent performance experiments. A fresh PostgreSQL/pgvector cluster and TCP HTTP server are created for every invocation. Both connection modes use the same restricted application account; the pool is opt-in. This is a sequential, one-user measurement, **not** a concurrent load test.

Seed 57121 shuffles 48 synthetic suppliers × two queries. Each supplier has three invoices, exactly two with outstanding balances. An authenticated buyer sends 96 cold-answer calls over one established MCP client and repeats those exact 96 calls over the same HTTP session. “Cold” means cache miss for that question; neither the database nor process is cold for every call. Each pass records every timestamp in nanoseconds, checks every answer against its route, value/unit or supplier identity, and checks server audit counts. The timer starts immediately before the MCP client call and ends when its result returns: it includes TCP/framework/server handling, not MCP initialization. Gold validation runs outside the timed interval. Save signed-in loopback diagnostic receipts only; never write tokens or connection strings.

Use nearest-rank p50 and p95 from all raw samples, within each execution and pooled by identical transport arm. Retain every admitted invocation and summarize failed invocations separately. No latency timeouts or threshold misses may be omitted. If the process or fixture fails, report the failure, correct the setup, predeclare a new complete series, and retain the original failure in the notes.

```sh
export CT_KL_CACHE_NATIVE=1 CT_KL_HTTP_DIAGNOSTIC=1
for trial in direct-1 pooled-1 pooled-2 direct-2; do
  CT_KL_HTTP_ARM="${trial%-*}" python -m pytest -qs knowledge/tests/test_served_financial_timing.py \
    --junitxml="$trial.xml" > "$trial.log" || exit 1
done
```

Results apply to this 48-supplier/144-invoice, no-document corpus, not to the historical 5,665-document, four-persona Gate 8 dataset or to a real client deployment. No hybrid search, real Keycloak login, model quality or general field SLO is measured.

## First complete series: 768/768 correct responses

Revision `84dce3b9d9dace5b1ebce465acf13163fa441dfe`, PostgreSQL 16.2 with pgvector 0.6.2 on authenticated local TCP. All four invocations passed on the first attempt. Each result's route, scope-visible supplier or exact two-record count, units (for counts), and cache state matched; 768 database audit outcomes reconciled, including 384 repeats. The model did not generate these answers.

| Metric (96 observations per mode) | Direct p50 | Direct p95 | Opt-in pool p50 | Opt-in pool p95 |
|---|---:|---:|---:|---:|
| Cold supplier lookup | 24.922 ms | 30.029 ms | 8.160 ms | 12.962 ms |
| Cold financial count | 25.986 ms | 31.536 ms | 8.465 ms | 16.107 ms |
| Repeat supplier lookup | 11.860 ms | 13.997 ms | 6.124 ms | 9.033 ms |
| Repeat financial count | 11.723 ms | 15.606 ms | 6.154 ms | 9.648 ms |

The [machine-readable receipt](served-http-pg16-84dce3b.json) contains every raw interval, per-run summaries and source log hashes. The pool reduced the observed p95 for all four series on this workload. This narrows uncertainty about the **actual served** SQL and lookup paths but is not a replacement for the larger Gate 8 replay or a throughput/availability claim. The pool remains disabled by default.
