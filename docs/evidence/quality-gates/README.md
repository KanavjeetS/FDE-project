# Load-verdict controls

Eight synthetic pairs of Locust CSV/host JSONL inputs are passed to the real CLI in fresh subprocesses. They test the verdict implementation, not ERPNext throughput. The original main (`a56110c`) returned the expected exit code in 3/8 cases; the candidate returns it in 8/8. Both accepted healthy input and rejected slow reads and a recorded OOM. Only the old version passed the five invalid or inconsistent cases. A malformed measurement (exit 2) is distinct from a real measured threshold miss (exit 1).

```sh
python scripts/bench_load_gate.py
mkdir -p build
git show a56110c:tests/load/thresholds.py > build/base-load-thresholds.py
python scripts/bench_load_gate.py --implementation build/base-load-thresholds.py
```

The baseline run intentionally exits 1 because its verdicts disagree with the controls. See [base](base.json) and [candidate](candidate.json) for the fixture and executable SHA-256 values and individual outcomes. These controls were developed while fixing the gate, **not** independently blinded test cases.

## Separate end-to-end evidence (not a new production score)

| Question | Evidence | What it does **not** show |
|---|---|---|
| Can invalid assistant proposals pass? | [Independently sealed proposal-gate results](assistant-independent.md): strict typed protocol rejected 12/12 invalid cases and accepted 11/12 positives. | Accuracy of the model producing proposals; legacy free-prose cases remain weak. |
| Can a real model use the protocol? | [Offline Qwen diagnostic](../../../assistant/evals/local-model-diagnostic/README.md): 8/8 genuine attempts, **0 useful accepted**. | General production-model accuracy, paid-model performance, or operating benefit. |
| Does the cache preserve scope/generation and reduce latency? | [Native local/hosted comparison](../../../knowledge/evidence/cache/README.md), [optional reader pool](../../../knowledge/evidence/cache/optional-reader-pool-results.md), [served HTTP diagnostic](../../../knowledge/evidence/cache/served-http-protocol.md). | The native query benchmark is not user-perceived latency. The signed HTTP check exercises actual queries but only one synthetic persona and a small corpus. |
| Can the local developer UI be exposed? | [Loopback boundary and limits](../../../webapi/LOCAL_DEVELOPMENT.md). | Enterprise SSO or permission to put the passwordless role picker on the public internet. |

The [physical backup and checkpoint rollback drill](../NATIVE_SCOPED_RECOVERY.md) uses two disposable PostgreSQL instances, not production. The [four-persona served workload](../../../knowledge/evidence/multipersona/) tests concurrent allow/deny, counts and cache separation. The 139.392 ms concurrent warm SQL p95 in its original local run is retained; sequential timings must not substitute for it. A [second independent bounded-choice model experiment](../../../assistant/evals/bounded-choice/) produced no useful answer on six answerable questions, despite bounded structured alternatives. The result for unanswerable controls is not useful-answer coverage.
