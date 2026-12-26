# P2P Control Tower

An analyst investigating a blocked invoice needs to know which purchase order, receipt, rule and approval explain it. This project ingests procure-to-pay records, maps them to a common ontology, and serves an exception workbench with governed ERPNext actions. The knowledge service and assistant are separate: one returns permission-scoped evidence; the other can propose structured actions. A model response is not an ERP write.

## What you can verify

- **Ask a procurement question.** The [financial routing tests](knowledge/tests/test_financial_intents.py) distinguish “how many open invoices?” from “what is their value?” and check the caller's permitted records. A [four-persona HTTP run](knowledge/evidence/multipersona/README.md) checks actual signed requests, answer units, caches and audit entries. Its [timing trace](knowledge/evidence/multipersona/TAIL-DIAGNOSIS.md) also shows where concurrent requests still slow down.
- **Try a recovery scenario.** The [restore drill](docs/evidence/NATIVE_SCOPED_RECOVERY.md) takes a physical PostgreSQL backup, rejects a corrupted copy and restores permissions, audit data and cache state to a known checkpoint. Later committed writes are intentionally lost at rollback; this is not a production recovery-time guarantee.
- **Follow a human decision through failure.** The [decision and recovery contract](assistant/REVIEW-DISPATCH.md) explains what happens if two analysts disagree or an action acknowledgment is lost. With PostgreSQL binaries on your PATH, use the locked workspace setup below, then run `uv run --no-sync python infra/scripts/check_dispatch_fixture.py /tmp/fde-dispatch-new.xml` with a fresh receipt filename. It starts its own disposable database and substitutes a local action recorder; it never contacts ERP. The reviewer name is an operator label, not verified SSO.
- **Separate model output from evidence.** The [evidence index](docs/evidence/quality-gates/README.md) shows both what the validator rejected and where real local model attempts failed to produce useful answers. A passing validation test is not evidence that a model can solve the task.

## Follow one case through the code

| Stage | What to inspect |
| --- | --- |
| Collect and normalize | [Connectors](dataplane/src/ct_dataplane/connectors) turn source records into envelopes; [loader](loader/src/ct_loader) stages records and builds the Postgres ontology. The [data credits](DATA_CREDITS.md) distinguish public data from generated records. |
| Detect and investigate | [Rules, features and conformance](logic/) feed the exception inbox. [Workbench API routes](webapi/src/ct_webapi/routes) and the [React client](web/src) expose exceptions, orders, suppliers, actions and events. |
| Retrieve supporting evidence | The [knowledge MCP service](knowledge/src/ct_knowledge/mcp_server.py) routes requests to structured metrics, related records or hybrid passage search. [Scoped DB transactions](knowledge/src/ct_knowledge/db.py) apply the caller’s principals. |
| Recommend or act | The [assistant](assistant/src/ct_assistant/run.py) uses a typed tool surface and [validators](assistant/src/ct_assistant/validate). The separate [action service](actions/src/ct_actions) and [ERPNext hooks](erpnext/ct_hooks) govern write-back. |
| Operate | [Design and boundaries](docs/DESIGN.md), [API contract](docs/API.md), [runbook](docs/RUNBOOK.md), [deployment infrastructure](infra/deploy) and [stage-by-stage acceptance criteria](docs/BUILD_PLAN.md). |

## Start without a service account

Python 3.12 and uv are required. From the repository root:

```sh
uv sync --locked --all-packages
uv run --no-sync pytest -q tests/load/test_thresholds.py dataplane/tests/test_connector_documents.py
uv run --no-sync pytest -q --cov
```

The base install omits the optional OCR engine. The document tests use a converter double; they **do not** certify OCR/model quality. For actual PDF, DOCX and image ingestion, run `make py-install` (equivalent to `uv sync --locked --all-packages --extra documents`); Docling can download model weights on first use. Do not enable that path just to run offline tests.

**The workbench sign-in is a local developer role picker, not SSO.** Its server accepts only a loopback peer and local Host/origin, rejects forwarding headers, and refuses non-local deployment mode. Do not publish it through a tunnel or a proxy that rewrites away the original request. The knowledge MCP service's OIDC checks do not authenticate the workbench. [Boundary and examples](webapi/LOCAL_DEVELOPMENT.md).

For the web client use Node 24 and `make test-web`. For a disposable, integrated stack, initialize the pinned submodules and follow [local setup](docs/YOU_PROVIDE.md) and the [runbook](docs/RUNBOOK.md). The Docker profiles, data pipeline and seeded learner sites are **not** created by the offline checks above. `make seed` also has an external trainer prerequisite: do not point it at client data or treat it as a fresh-clone quick start. Do not run write-back, learner reset or infrastructure commands against production to try this repository.

## What the recorded evidence supports

- [Gate 8 measurements](docs/evidence/gate8/bench.md) report a loopback MCP benchmark, **not** production traffic. On that run, hybrid p95 was 127.941 ms against 300 ms (pass). SQL was 145.604/100 ms, lookup 101.687/100 ms, and cache hits 36.331/20 ms (all missed). Graph p95 was 784.407 ms with no defined budget. The in-process repeat timings in the ablation table are **not** comparable HTTP results.
- [Agent context comparison](docs/evidence/agent-bench/static.md) reports a 98.7% smaller **estimated static context** for the ontology arm. This is not measured provider spend, end-to-end accuracy or live token savings.
- [Independent proposal validation](docs/evidence/quality-gates/assistant-independent.md): the strict typed protocol blocked 12/12 invalid controls and retained 11/12 valid ones. Unrestricted legacy prose did not improve on a separate packet. Neither result measures a model's ability to produce the expected protocol.
- [Load acceptance CLI](tests/load/thresholds.py) reads Locust stats and host samples. It reports per-endpoint worst read/write p95, not a pooled percentile. Missing observations or totals that do not reconcile cannot establish a passing run. A valid parser verdict alone is not a load test. Run `python scripts/bench_load_gate.py` for [eight synthetic controls](docs/evidence/quality-gates/candidate.json); the [same controls at base](docs/evidence/quality-gates/base.json) distinguish real fixes from unchanged passing controls.
- The presence of Terraform and a manual staging workflow does not establish a live deployment, rollback exercise or business outcome. [Original design brief](docs/BRIEF.md) and [design decisions](docs/DECISIONS.md) describe intent; consult measured results before citing a claim.
