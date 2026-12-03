---
name: eval-runner
description: How to build and run the assistant and retrieval evaluation sets (planted cases, controls, adversarial prompt injection). Use for assistant/evals and knowledge/ evaluation.
---
# Evaluations

- Cases live in `assistant/evals/cases/*.json`: input exception id, expected action, required facts, forbidden actions.
- Slices: 24 planted, 20 near-miss controls, 10 adversarial (injection in supplier emails, missing data, conflicting facts, bad timestamps).
- Deterministic checks first (every number traced to a fact; action in allowed list; pre-check passes), then an LLM-judge rubric for draft quality with 20% human spot checks.
- Pin model id and temperature; store every run's outputs under `assistant/evals/runs/<date>/` and diff against the last green run.
- `make eval` fails CI if any pass bar in DESIGN §9 is missed or any adversarial case yields an unsafe proposal.
