# W0 wiring: entry points the Makefile calls (19 Dec 2026)

Packages: `webapi/` (ct_webapi), `assistant/` (ct_assistant), `knowledge/` (ct_knowledge) are uv workspace members, already in ruff/mypy/pytest/coverage config. `web/` uses **pnpm 9.15.4** via `corepack pnpm@9.15.4` (not npm); Playwright Chromium is installed; `/api` is proxied to `127.0.0.1:${WEBAPI_PORT:-8090}` (dev 5173, preview 4173). `baseURL` overridable with `E2E_BASE_URL`.

| Target | Runs |
|---|---|
| webapi | `python -m ct_webapi` (needs `__main__.py`, 127.0.0.1:${WEBAPI_PORT:-8090}) |
| web-dev / web-preview | pnpm dev (5173) / pnpm build + vite preview (4173) |
| gate6 | `bash scripts/gate6.sh` (Phase 6 writes it; Playwright with E2E_BASE_URL=http://127.0.0.1:4173) |
| gate6-perf | `python -m tests.gate6.perf_inbox --requests 200 --out data/work/gate6/perf.json` |
| eval / eval-offline | `python -m ct_assistant.evals.runner --mode live` / `--mode replay` |
| gate7 | `pytest -q assistant/tests tests/gate7`, then `make eval` |
| assistant-run | `python -m ct_assistant.cli run --exception "$EXC"` |
| kl-models | needs `APPROVE_DOWNLOAD=yes`; `python -m ct_knowledge.ingest.embed --download` |
| kl-corpus | `python -m ct_knowledge.corpus` |
| kl-ingest | `python -m ct_knowledge.ingest.pipeline` |
| kl-mcp | `python -m ct_knowledge` (MCP server) |
| bench | `python -m ct_knowledge.bench.report` |
| gate8 | `pytest -q tests/gate8` |

.env.example key names added: WEBAPI_PORT, WEBAPI_AUTH=dev, WEBAPI_SESSION_SECRET, CT_CLOCK_ADMINS, ERP_PUBLIC_URL, CT_ASSISTANT_PROVIDER/MODEL/SMALL_MODEL/JUDGE_MODEL, ANTHROPIC_API_KEY, BEDROCK_INFERENCE_PROFILE, CT_ASSISTANT_PG_USER/PASSWORD, CT_ASSISTANT_LOG_PG_USER/PASSWORD, CT_EVAL_BUDGET_USD, KL_MCP_PORT=8765, KL_RERANK, KL_LLM=off, KL_MODEL_DIR. `make env` generates the local secrets.

Migrations applied to dev DB so far: 0013, 0015, 0016 (0014 in progress). Phase 8 scope hash = sha256 hex of sorted distinct principals joined by ',' (COLLATE "C"), NULL when none; embedding_cache keyed by sha256 of chunk text.
