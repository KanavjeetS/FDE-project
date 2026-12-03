# P2P Control Tower — Claude Code starter kit

This kit is everything Claude Code needs to build, test and deploy the project:
a multi-source data layer feeding one ontology (open-foundry), rules and models
that flag procure-to-pay problems, audited actions written back to ERPNext, a
workbench, an AI assistant, and the enterprise knowledge-layer service.

## Start here (15 minutes)

1. Read `docs/YOU_PROVIDE.md` and tick off everything in **Before day 1**.
2. Create an empty GitHub repo (private), clone it, and copy this whole kit into it.
3. Copy `.env.example` to `.env` and fill it in. `.env` is git-ignored; never commit it.
4. Put the downloaded datasets in `data/raw/` (git-ignored) or in your S3 bucket
   (see `docs/YOU_PROVIDE.md` for the exact layout).
5. Open the repo in Claude Code and paste the **Kickoff prompt** from `docs/PROMPTS.md`.
6. Then run one phase at a time with the phase prompts in `docs/PROMPTS.md`.
   Approve each phase plan before Claude Code writes code, and check each gate yourself.

## What is in the kit

| Path | What it is | Who reads it |
| --- | --- | --- |
| `CLAUDE.md` | Rules Claude Code follows on every task: stack, layout, standards, definition of done | Claude Code (automatically) |
| `docs/DESIGN.md` | The full system design (source of truth) | Both |
| `docs/BUILD_PLAN.md` | Phases 0–9: deliverables, acceptance gates, order | Both |
| `docs/EXECUTION_PLAN.md` | How the build runs: model routing, skills per phase, review findings and ADR proposals, phase task owners | Both |
| `docs/DECISIONS.md` | Accepted ADRs (ADR-0, 6, 7; ADR-1 to 5 live in DESIGN §13) | Both |
| `docs/BRIEF.md` | The original brief, verbatim, and where DESIGN resolved each point | Both |
| `docs/DATASETS.md` | Every dataset: URL, size, checksum, licence, landing folder, source placement | Both |
| `docs/PROMPTS.md` | Copy-paste prompts: kickoff + one per phase | You |
| `docs/OPEN_FOUNDRY.md` | How we use open-foundry, the spike results, the patches it needs | Both |
| `docs/YOU_PROVIDE.md` | Accounts, keys, data, decisions you must supply | You |
| `.claude/settings.json` | Permissions (what Claude Code may run) and hooks (auto-format, tests) | Claude Code |
| `.claude/agents/` | Sub-agents: code reviewer, security reviewer, test writer | Claude Code |
| `.claude/skills/` | Project skills: ERPNext API, ODL domain packs, connectors, evals | Claude Code |
| `.mcp.json` | MCP servers for the project (Playwright for UI tests) | Claude Code |
| `.env.example` | Every secret and setting the system needs | You |
| `spike/` | Evidence from the design phase: the P2P domain pack, the mock ERPNext, the knowledge-layer benchmark | Claude Code |

## How the system runs once built

- **Locally:** `make up` starts ERPNext, open-foundry, Postgres, the data plane and the
  workbench in Docker Compose; `make seed` loads the sample; `make test` runs everything.
- **On AWS:** `make deploy ENV=staging` (Terraform + Docker Compose on EC2, Mumbai).
- **Day to day:** analysts work in the workbench inbox; every action goes through the
  action service, is audited, and is written back to ERPNext.
