# M1 · Public baseline protocol v1

Comparison only. No feature work, migration, deployment or private oracle. The qualification target is a reproducible observation of two specific revisions, including failures. No outcome here authorizes advancement, establishes an independent holdout or grants VE points.

## Before measurement

- Main a56110c77807caffacc600a1a2f30357447621af and PR 3 dcb69a896d13daa39171d2e6bcd9e6923a63e17c must be present in the local Git object store. Ref names are never execution inputs.
- Use Python 3.12 and openpyxl 3.1.5. Export clean snapshots twice. Use one pinned draft verdict driver with each revision's own threshold evaluator. Record timings separately and compare deterministic receipts including returned verdict codes. Record source-tree and lockfile identities.
- Run all 65 public reference vectors, nine controlled R1/R2 probes, three routing questions, the collision triplet, the three hash-pinned permitted workbook placements and all offline acquisition tests. The two identical workbooks are one content family. No file enumeration in the handoff directory. Do not load answer manifests.
- Preserve the original Phase 1 evidence. Expect 14 offline checks, 65 matching rule vectors, 3/8 and 8/8 matching telemetry controls and raw exit codes 1 and 0 for main and draft respectively. Record the known over-order result, route differences and first-sheet-only behavior. Missing inputs or changed signatures must fail the reproduction check. The expected discrepancies are not product passes.
- Public E02 exercises must distinguish correct, empty, malformed, wrong evidence and unauthorized outputs and prevent a positive judge from overriding any deterministic error. Public examples remain permanently ineligible for blind use.
- Freeze the candidate-independent public protocol separately from any E01 commitment. A separate custodian must sign the private corpus, family partition, oracle, evaluation tools and denial cases, control runtime access and disclose only a public commitment. Stop before feature work pending that boundary. No model, API keys or real transactions.

## Local replay

Run from a complete Git clone on Linux with Python 3.12, openpyxl 3.1.5 and jsonschema 4.26.0. The public control unit tests use only the standard library. Supply an extracted, integrity-checked v2 fixture directory. Do not mount private evaluation files. Keep output outside Git. Choose a fresh destination every time.

~~~bash
python -IB -m unittest discover -s tests/vaktavya -v
python -B tests/vaktavya/replay.py ../spec/04_synthetic_data/fixtures ../run-01
python -B tests/vaktavya/check_receipts.py ../run-01
~~~

The runner uses clean Git archives without submodule initialization, a temporary home, explicit probe paths and three byte-verified copies of source workbooks. It executes trusted pinned project code. This is process isolation on one host. Use network containment at the host boundary for assurance. No service ports or IdP are required.

The independent public observations established one canonical SHA-256 fingerprint per deterministic payload. Fingerprints detect regressions in vector identity, type, verdict, case order, lock and tree provenance. The checker also validates tool hashes, fixture identities, run indices, envelope structure and eleven deliberate corruptions per run. A digest cannot prove the identity of a signer or that a test actually ran. Never use these fingerprints in product logic, retrieval or blind evaluation. Preserve incomplete runs. Compare revised products against these historical witnesses separately, never replace the controls to fit a new candidate.

## Scope of automation

The manual or reusable CI job checks only public unit controls. It has read-only repository permission. No checkout of evaluation content. For disposable local execution supply the digest of an approved, already present Python 3.12 image via the example variable, then run the following.

~~~bash
docker compose -f infra/compose.vaktavya.yml run --rm controls
docker compose -f infra/compose.vaktavya.yml down
~~~

This profile runs only standard-library controls under a non-root UID with no network, a read-only code mount and temporary memory storage. Neither this profile nor the workflow runs the private holdout or substitutes for native service integration. No credentials or live effects are needed. The manifest schema is for public diagnostics only. The original QA result schema and signing rules continue to govern release evidence.
