# Load-verdict controls

Eight synthetic pairs of Locust CSV/host JSONL inputs are passed to the real CLI in fresh subprocesses. They test the verdict implementation, not ERPNext throughput. The original main (`a56110c`) returned the expected exit code in 3/8 cases; the candidate returns it in 8/8. Both accepted healthy input and rejected slow reads and a recorded OOM. Only the old version passed the five invalid or inconsistent cases. A malformed measurement (exit 2) is distinct from a real measured threshold miss (exit 1).

```sh
python scripts/bench_load_gate.py
mkdir -p build
git show a56110c:tests/load/thresholds.py > build/base-load-thresholds.py
python scripts/bench_load_gate.py --implementation build/base-load-thresholds.py
```

The baseline run intentionally exits 1 because its verdicts disagree with the controls. See [base](base.json) and [candidate](candidate.json) for the fixture and executable SHA-256 values and individual outcomes. These controls were developed while fixing the gate, **not** independently blinded test cases.
