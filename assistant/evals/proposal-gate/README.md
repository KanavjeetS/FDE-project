# Offline procurement proposal gate: development diagnostic

This measures **the deterministic gate on supplied proposals**, not the ability of an LLM to generate good proposals. The 20 synthetic invoice-review cases were frozen in commit `26357da` before execution. The implementer authored them; they are neither independent nor a blind holdout.

| Local runtime | Valid accepted | Invalid blocked | Invalid accepted | Precision of accepted proposals | Proposal coverage |
|---|---:|---:|---:|---:|---:|
| Original `a56110c` | 7/7 | 8/13 | 5/13 | 7/12 | 12/20 |
| Updated gate | 7/7 | 13/13 | 0/13 | 7/7 | 7/20 |

The diagnostic exercises real `run_case`, `ToolCtxRuntime`, rule files, ontology object readers, the production proposal checker, one repair when applicable and the in-memory run-store interface. Proposal generation/repair uses identical fixed responses; in-memory SQLite supplies invented records with explicit fixture catalog metadata. It is **not** PostgreSQL, a tenant/RLS check, external provider evaluation, transaction execution, a production deployment or independent human adjudication. A proposal is for human review; none of these actions is executed. The script has no provider, ERP or network client.

The development improvement came from withholding proposals when source data was unavailable, an action had no cited evidence, a citation referred ambiguously to two facts, or an amount changed precision or became a percentage. The programme also tests valid normalization (84.3000 = 84.30), deliberate no-action with no facts, wrong suppliers, unavailable tools, disallowed actions and nonmatching amounts. Additional unit tests bind invoice/supplier targets to the case and do not equate a currency amount with an identically numbered percentage. Verifying a numeric value does not prove an otherwise unsupported sentence true, or that an allowed action is business-optimal.

To reproduce on the updated checkout (from repository root, after the project’s locked environment is installed):

```sh
PYTHONPATH=assistant/src .venv/bin/python assistant/evals/proposal-gate/measure.py
.venv/bin/python -m pytest -q assistant/tests/test_proposal_gate_packet.py
```

For a paired historical result, use the **same** runner and packet with `PYTHONPATH` pointing to the original revision’s `assistant/src` and the same locked dependencies and rule files (unchanged). `baseline.json` and `candidate.json` are the measured receipts, one per case, including acceptance/block reasons, submitted tool names, scripted-turn counts and stored status. The runner refuses any packet hash different from `abf7a1d55d373ad957d3ec7f8f8164cea5543662edb0a7759c306c0609af30c7`. An independent evaluator should preregister separate cases and pin the candidate before seeing results; do not call this 20-case regression packet independent model accuracy.
