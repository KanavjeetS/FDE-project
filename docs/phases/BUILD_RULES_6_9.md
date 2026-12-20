# Build rules for Phases 6 to 9 (lead decisions, 19 Dec 2026)

Every builder agent reads this before its task. The phase plan (`docs/phases/PHASE_N_PLAN.md`) is the spec; where this file differs, this file wins.

## Owner decisions (19 Dec 2026)
- Deadline: submission tomorrow. Priority is a complete, honest **course pack** (Phase 9) backed by working phases 6 to 8.
- **Phase 7:** no live model credential. Build and test everything offline (fake and replay clients). `make eval` must exist and run when a key is present; Gate 7's live eval is recorded as NOT RUN in ADR-22, never faked.
- **Phase 9:** write Terraform and validate/plan it with no AWS spend; do not deploy. Gate 9 "deployed" and the 30-site AWS load test are recorded as NOT RUN with the ready-to-run commands.
- Trainer answer key goes to a private GitHub repo (the lead does this).

## Lead decisions (recorded in each phase ADR)
- Migration numbers: **0014 = Phase 6 workbench**, **0015 = Phase 7 assistant**, **0016 = Phase 8 knowledge layer**. ADRs: **21 = P6, 22 = P7, 23 = P8, 24 = P9**.
- Phase 6 sign-in: development sign-in (signed HttpOnly cookie + CSRF), Keycloak deferred.
- Phase 7: gate on the kit's 24 planted cases, report R7/R8 separately; judge bar mean >= 4.0 and no case < 3; replace "low temperature" with pinned model + fixed effort + JSON schema; per-run budget cap $20.
- Phase 8: generated seeded corpus (no owner dataset exists); local models `BAAI/bge-small-en-v1.5` and optional reranker may be downloaded with pinned revisions; answers without an LLM by default; Keycloak client `ct-kl` may be added; `security_invoker` views instead of RLS on `ont.*` accepted.
- Free local libraries are allowed (Playwright Chromium, npm packages named in the plans, fastembed). No paid services.

## Working rules (non-negotiable)
- Repo: WSL Ubuntu-24.04 `/home/itkanavjeet/src/FDE-project`. Edit ONLY through `\\wsl.localhost\Ubuntu-24.04\home\itkanavjeet\src\FDE-project\...`, never `D:\home`.
- Commands: `wsl -d Ubuntu-24.04 -- bash -s <<'EOF' ... EOF`, with `export PATH="$HOME/.local/bin:$PATH"` and `< /dev/null` on docker, uv, make, npm.
- Touch only the files your task owns. **Do not edit** the root `pyproject.toml`, `uv.lock`, `Makefile`, `.env.example`, or another task's files unless your task says so; ask the lead in your report instead.
- Test file basenames must be unique across the whole repo (tests dirs have no `__init__.py`): prefix with the package, e.g. `test_webapi_inbox.py`, `test_kl_router.py`.
- Wiring in place (W0): Makefile targets and module entry points are listed in `docs/phases/W0_WIRING.md`; match those module names.
- Tests first: write the failing test, then the code. Coverage >= 85% per Python package. ruff 0.17.6 (`uvx ruff@0.17.6 check` / `format --check`) and `uv run mypy` clean on what you touch.
- Secrets: never print, log or commit them; never read or cat `.env`. For live runs source it silently in the subshell: `set -a; . ./.env 2>/dev/null; set +a`.
- Never open `trainer/answer_key*.json` or `answer_key_hidden.json`; only the trainer scorer reads them.
- **No git commits** (the lead commits; the pre-commit hook stashes other agents' work).
- Never run `make build-erp`, `reset-learner`, `reset-project`, `reset-bridge`, or touch `erp.localhost` or golden. If ERPNext code changes: thin-layer rebuild (see RUNBOOK Phase 5), `make up-erp`, then `bench --site learner1.localhost clear-cache`.
- Stop and report if D: has less than 15 GB free or WSL memory is exhausted.
- Report: files, test counts, what passed live, what you could not close. Be brief and exact; mark figures measured or inferred.
