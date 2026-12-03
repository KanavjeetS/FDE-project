# Prompts for Claude Code

Paste one prompt at a time. Each phase starts in **plan mode** (Shift+Tab until the mode
shows "plan"), so Claude Code proposes a plan before it writes code. Approve the plan,
let it build, then run the gate yourself before moving on.

---

## Kickoff prompt (paste first, once)

```
You are the lead engineer on this repository. Read, in this order:
CLAUDE.md, docs/DESIGN.md, docs/BUILD_PLAN.md, docs/OPEN_FOUNDRY.md, docs/YOU_PROVIDE.md,
and everything under spike/.

Then, without writing any code yet:
1. Summarise the system in 10 lines so I can confirm you understood it.
2. List every gap, contradiction or risk you see between DESIGN.md, BUILD_PLAN.md
   and the spike results, with a proposed resolution for each.
3. Check my environment: versions of docker, git, python, uv, node, pnpm, go, gh, aws.
   Report what is missing against docs/YOU_PROVIDE.md. Do not install anything system-wide
   without asking.
4. Check whether .env exists and which variables from .env.example are still empty
   (names only, never values).
5. Propose the exact task list for Phase 0 with the files you will create.

Stop and wait for my approval after step 5.
```

## Phase 0 — Bootstrap

```
Execute Phase 0 from docs/BUILD_PLAN.md exactly. Create the repository layout from CLAUDE.md,
the uv workspace, the Makefile, pre-commit, GitHub Actions CI, and infra/docker-compose.yml.
Add my open-foundry fork (URL in .env as OPEN_FOUNDRY_FORK_URL) as the submodule
platform/open-foundry. Build ERPNext v16.61.x with frappe_docker as a custom image that
includes an empty Frappe app ct_hooks. Work on branch phase-0, commit in small steps,
open a PR with gh when done, and run the code-reviewer agent on it.
Finish by running `make up && make test` and show me Gate 0 evidence.
```

## Phase 1 — Data plane

```
Execute Phase 1 from docs/BUILD_PLAN.md, using the connector skill in
.claude/skills/connector-authoring. Start with envelope.py, the connector interface,
staging schemas and the cursor/dead-letter tables, with tests. Then build connectors in this
order: tabular (CSV/Excel), local_files, s3 (MinIO), documents (Docling), xes/ocel, gleif,
postgres_cdc, mysql_mariadb, erpnext, rest_api, sharepoint (mocked unless SHAREPOINT_* is set).
Then de-duplication (link, never delete) and the DQ report. Generate small fixtures for every
source type under tests/fixtures. Show me Gate 1 with `make ingest-demo`, including a second
run that ingests zero new rows.
```

## Phase 2 — open-foundry

```
Execute Phase 2 from docs/BUILD_PLAN.md using docs/OPEN_FOUNDRY.md and the odl-domain-pack
skill. First, in platform/open-foundry on branch ct-patches, write failing tests for the three
patches, then fix them. Run open-foundry in production mode (Keycloak, OpenFGA, CEL
evaluator). Grow spike/p2p-pack into packs/p2p per DESIGN.md §4 and §7. Build
dataplane/bridge. Run the security-reviewer agent on the patches. Show me every item of
Gate 2 as a runnable test, including the refusal cases. If a Gate 2 item cannot pass,
stop and write an ADR with the fallback from docs/OPEN_FOUNDRY.md.
```

## Phase 3 — BPI loader and ERPNext projection

```
Execute Phase 3 from docs/BUILD_PLAN.md following DESIGN.md §2 and §5 and the
erpnext-writeback skill. Cross-check BPI counts against DESIGN.md before building anything
on top. Keep planting code and answer keys under trainer/ and add trainer/ to the learner
export exclusion list. Run the ERPNext projection inside the backend container, in
chronological order, for the whole-PO sample. Produce the clean-base and golden backups and
`make reset-learner`. Show me Gate 3.
```

## Phase 4 — Logic

```
Execute Phase 4 from docs/BUILD_PLAN.md following DESIGN.md §6. Features in SQL, decisions
in Zen JSON tables with fixtures, exceptions keyed by rule + object. Build the replay clock
first. Report planted-error recall and control false positives per rule, and fill the miss
log. Run everything twice and prove results are identical. Show me Gate 4.
```

## Phase 5 — Actions and write-back

```
Execute Phase 5 from docs/BUILD_PLAN.md following DESIGN.md §7 and the erpnext-writeback
skill. Implement the outbox, idempotency (ct_action_id), on-behalf-of with the ct_hooks
Frappe hook, the five actions, compensating undo and the hash-chained audit log. Write
fault-injection tests: timeouts, 429, 500, duplicate delivery. Run the security-reviewer
agent. Show me Gate 5 against a real ERPNext site.
```

## Phase 6 — Workbench

```
Execute Phase 6 from docs/BUILD_PLAN.md following DESIGN.md §8. Use the Playwright MCP
server for end-to-end tests. Every action button shows its pre-check result before click.
Load-test the inbox with 10,000 exceptions. Show me Gate 6 with screenshots.
```

## Phase 7 — Assistant

```
Execute Phase 7 from docs/BUILD_PLAN.md following DESIGN.md §9 and the eval-runner skill.
Tools are read-only and typed; every number in a draft is validated in code against
the ontology. Build the 54-case evaluation set and wire `make eval` into CI. Include the
10 adversarial cases (prompt injection in supplier emails). Show me Gate 7 results.
```

## Phase 8 — Knowledge layer (parallel track; needs the user's synthetic data)

```
Execute Phase 8 from docs/BUILD_PLAN.md following DESIGN.md §11, starting from
spike/kl_bench. Ingest my dataset in data/raw/enterprise/ through the Phase 1 connectors.
Run the naive pipeline first and record its numbers, then add one optimisation at a time
and record each. Build the MCP server with identity from the authenticated session and
Postgres RLS. Write cross-user read tests. Show me Gate 8 as a before/after report.
```

## Phase 9 — Proof, deployment, course pack

```
Execute Phase 9 from docs/BUILD_PLAN.md. Write Terraform for ap-south-1, show me
`terraform plan` and wait for my approval before any apply. Deploy staging from CI, run the
30-site load test and the restore rehearsal, run the hidden-set proof, and assemble the
course pack. Show me Gate 9.
```

## Useful one-liners during the build

- `Review the last commit with the code-reviewer agent and fix what it finds.`
- `Run the security-reviewer agent on actions/ and assistant/.`
- `Update docs/DESIGN.md and add an ADR for the change we just agreed.`
- `Show me which Gate N items pass and which fail, with the command for each.`
