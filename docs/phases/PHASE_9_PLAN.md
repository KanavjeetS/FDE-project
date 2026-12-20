# Phase 9 — Proof, deployment, course pack: plan and build spec

Status: draft for owner approval, 19 Dec 2026. Source of truth: kit `docs/BUILD_PLAN.md` Phase 9,
`docs/EXECUTION_PLAN.md` §5 Phase 9 and §6, `docs/DESIGN.md` §10 (proof), §12 (AWS), §14 (course),
§16 (credits), kit `CLAUDE.md` rule 10 (ask before any paid service or anything irreversible on AWS).
Deviations need an ADR; this phase records them in **ADR-24**.

Two tracks:

- **Track A, no AWS spend.** Built and run on the laptop now: hidden-set proof run, Terraform written,
  validated and planned offline, local CI substitute, restore rehearsal, load-test harness at reduced
  scale, course pack, trainer repo ready to push.
- **Track B, needs the owner.** AWS profile and spend approval, a real `terraform plan` shown before
  any apply, the staging deploy, an optional 30-site load test on AWS, and the private trainer repo.

Phase 9 work in Track A does not depend on Phases 6 to 8, except the staging deploy (deploys what is
on `main`) and the course-pack milestones text for weeks 5 and 6 (names the workbench and assistant).

## 1. Scope and Gate 9

Kit Gate 9: staging deployed from CI; load test passes; restore rehearsal under 30 minutes; trainer
answer key in a private repo. Build list adds: hidden-set proof run and miss log; Terraform for
ap-south-1 (EC2 `m7i.xlarge` for ERPNext, app host, S3, SSM, CloudWatch alarms, Budgets); course pack
(starter repo, milestones, marking scheme, `DATA_CREDITS.md`).

| ID | Check | Exact command | Pass | Track |
| --- | --- | --- | --- | --- |
| G9.1 | Hidden-set proof run, miss log | `make proof-hidden` | Run record `trainer/runs/proof-hidden-<sha8>.json` written; every miss has a row in `trainer/MISS_LOG.md` with a root-cause class; counts copied to `docs/evidence/gate9/G9.1.json`; rules not changed for the hidden set | A |
| G9.2 | Terraform static | `make tf-check` (= `terraform fmt -check -recursive infra/terraform`, `terraform -chdir=infra/terraform/envs/staging init -backend=false`, `terraform validate`, `uvx checkov -d infra/terraform --quiet --compact`) | All exit 0; checkov 0 failed HIGH/CRITICAL (each accepted skip has a reason inline) | A |
| G9.3 | Terraform offline plan | `make tf-plan-offline` (dummy keys, `offline = true` skips account and credential checks; no AWS call) then `uv run pytest -q tests/infra/test_terraform_plan.py` | Plan lists the expected resources; tests on `terraform show -json` pass (section 2, D4 list) | A |
| G9.4 | Local CI substitute | `make ci-local` | Same steps as `ci.yml` quality job all green; `build/ci-local/<sha>.json` holds SHA, step results and the log's sha256 | A |
| G9.5 | Staging deployed from CI | `make ci-local && make deploy ENV=staging && make staging-smoke ENV=staging` | Smoke: ERPNext `/api/method/ping` 200, app `/healthz` 200, deployed SHA on both hosts equals `git rev-parse HEAD`; evidence `docs/evidence/gate9/G9.5.json` | B |
| G9.6 | Restore rehearsal under 30 min | `make backup-all && make restore-rehearsal` | Printed `elapsed_s` < 1800; row counts of `ont.*` and the restored site's PO, PI, PR counts equal the source; checksums verified; evidence `G9.6.json` | A (B repeats it on AWS as the staging data load) |
| G9.7 | Load test, reduced scale (local) | `make provision-learners N=5 && make loadtest SITES=5 USERS=30 DURATION=10m` | p95 read < 2 s, p95 write < 5 s, error rate < 1 %, no container OOM, host free RAM > 1 GB throughout; `G9.7.json` | A |
| G9.8 | Load test, 30 sites (AWS) | `make provision-learners N=30 TARGET=staging P=4 && make loadtest SITES=30 USERS=30 DURATION=15m TARGET=staging` | Same thresholds, plus CPU < 85 % p95 on the ERPNext host; 4 parallel resets finish < 10 min each | B (owner decides) |
| G9.9 | Answer key private | `make check-private` (= `gh repo view KanavjeetS/fde-project-trainer --json visibility -q .visibility` is `PRIVATE`; `git -C trainer ls-remote origin` ok; main repo `git log --all --name-only \| grep -c answer_key` is 0; `uv run pytest -q tests/test_no_trainer_files.py`) | All true | B (owner approves the repo) |
| G9.10 | Course pack | `make course-pack` (builds `build/starter/`, runs `scripts/check_course_pack.py`) | Marking sums to 100 and carries the 50-cap rule; `DATA_CREDITS.md` covers every dataset in `docs/DATASETS.md` with its licence; starter has no `trainer/`, no `answer_key*`, no seed, AGPL `LICENSE`; starter `make lint` and its provided tests pass | A |
| G9.11 | Gate summary | `make gate9` (runs `tests/gate9`, reads the evidence files; live AWS checks only with `CT_GATE9_STAGING=1`) | Every Track A check green; Track B checks green or listed OPEN with the reason | A+B |

Honest reporting: if the owner does not approve AWS spend, G9.5 and G9.8 stay **OPEN** and the gate
summary says so. G9.7 is not a substitute for G9.8; ADR-24 records the reduced scale as a deviation.

## 2. Decisions (recorded in ADR-24)

- **D1 CI substitute.** GitHub Actions has been blocked by billing since 13 Dec. `scripts/ci_local.sh`
  runs the exact steps of `ci.yml`'s quality job (pre-commit with gitleaks, pytest with the 85 %
  coverage gate, ct_hooks host tests, web test and build) on a clean `git worktree` at `HEAD`, refuses
  a dirty tree, and writes `build/ci-local/<sha>.json` with each step's exit code and the sha256 of
  the full log. `make deploy ENV=staging` refuses to run unless that file exists for `HEAD` and is
  green. `.github/workflows/deploy-staging.yml` is also written (workflow_dispatch, `needs: quality`,
  GitHub OIDC role, no stored keys) so "deployed from CI" works unchanged once billing is fixed. Gate
  wording: "deployed by the CI-equivalent pipeline (ADR-24)" until a real Actions run exists.
- **D2 Staging topology.** Region `ap-south-1`. Two variables pick the shape:
  `topology = "single"` (default for staging: one `m7i-flex.large`, 8 GiB, free-plan eligible, runs
  core, erp, app; enough for 1 to 3 sites) or `"cohort"` (kit topology: ERPNext on `m7i.xlarge`,
  app on `m7i-flex.large`). The load test window uses `cohort`. Everything else is identical.
- **D3 Network and access.** One VPC, one public subnet, **no NAT gateway**, no SSH key, no port 22.
  Access by SSM Session Manager (shell and port forwarding). Security group ingress: none by default;
  optional `admin_cidr` opens 80/443 to the owner's IP only. No Elastic IP (released on stop, so a
  stopped stack pays no IPv4). IMDSv2 required, EBS gp3 encrypted, termination protection off for
  staging (it must be destroyable).
- **D4 Terraform layout and safety.** Local state, gitignored, never committed (an S3 backend is a
  later option). Secrets are never in Terraform: SSM SecureString parameters are created with value
  `"set-by-push-secrets"` and `lifecycle { ignore_changes = [value] }`; `infra/deploy/push_secrets.sh`
  writes the real values from `.env` through stdin, never on a command line. `offline = true` sets
  `skip_credentials_validation`, `skip_requesting_account_id`, `skip_metadata_api_check` and needs
  `ami_id` and `az` as inputs (no data sources), so plan runs with no account. Plan tests assert:
  region ap-south-1; instance types as per topology; `http_tokens = "required"`; every EBS volume
  encrypted; no SG rule from `0.0.0.0/0`; S3 bucket with public access block (4 true), versioning,
  SSE-S3, lifecycle 30 days on `backups/` and 7 on `releases/`; CloudWatch alarms CPU > 80 % 10 min,
  memory > 85 %, disk > 80 %, status check failed, each to an SNS email topic; a monthly COST budget
  with ACTUAL 50/80/100 % and FORECASTED 100 % alerts; IAM instance role = `AmazonSSMManagedInstanceCore`
  + read on `releases/*` + read/write on `backups/*` + `ssm:GetParametersByPath` on `/ct/staging/*`
  only; GitHub OIDC role (if `enable_github_oidc`) limited to `repo:KanavjeetS/FDE-project:ref:refs/heads/main`.
- **D5 Deploy mechanism.** `infra/deploy/deploy.sh`: checks the ci-local record; builds a release
  tarball of `HEAD` including submodules (`git ls-files --recurse-submodules`; excludes `trainer/`,
  `.env`, `data/`); uploads to `s3://<bucket>/releases/<sha>.tar.gz`; runs `AWS-RunShellScript` via
  SSM on each host: download, unpack to `/opt/ct/releases/<sha>`, switch `current`, fetch
  `/ct/staging/*` into `/opt/ct/.env` (root, mode 600), build `ct-erpnext` on the ERPNext host
  (`erpnext/build.sh`), `docker compose up -d` for that host's profiles, write `/opt/ct/DEPLOYED_SHA`.
  Data: the staging databases come from `make backup-all` artifacts in `s3://…/backups/` (public set
  only; the marking database and `trainer/` never leave the laptop). That restore is timed and is the
  AWS repeat of G9.6.
- **D6 Hidden-set proof run.** `infra/scripts/proof_hidden.sh`: creates `ct_marking` with
  `CREATE DATABASE ct_marking TEMPLATE controltower` (refuses if disk free < DB size + 15 GB), plants
  the hidden set there with `ct_trainer.run {apply,check,key} --set hidden --dsn-env CT_MARKING_DB`,
  runs `ct_logic.run --as-of end` with `PG_DB=ct_marking` (both `noer` and `a` labels), scores with
  `ct_trainer.score --key trainer/answer_key_hidden.json`, appends to `trainer/MISS_LOG.md`, then drops
  `ct_marking` unless `KEEP=1`. Refuses `PG_DB=controltower` for any hidden write. Prints counts only.
  **No rule, tolerance or setting is changed because of a hidden-set result**; misses are logged and
  classified, not fixed in this phase.
- **D7 Restore rehearsal.** `backup_all.sh` writes one checksummed set to `data/work/backups/full-<ts>/`:
  `pg_dump -Fc` of `controltower` (not `ct_marking`), the latest golden and clean-base site snapshots,
  a manifest with row counts and `SHA256SUMS`; `UPLOAD=1` copies it to S3 (Track B). `restore_rehearsal.sh`
  restores into a **separate compose project `ctrestore`** with its own volumes (the dev stack is
  stopped first for RAM and ports, never touched), from `make up-core up-erp` to verified counts,
  timing each step and the total. It refuses project name `ct`. The runbook it proves is the new
  RUNBOOK section "Restore".
- **D8 Load test.** Locust (Python, pinned in the root dev group; no binary download). Per simulated
  learner: API-key login to their own site, list and open Purchase Invoices and Purchase Orders, one
  hold then release on a draft-safe invoice every 2 min, one report page; ramp 1 user/s. Plus a
  reset burst: P sites reset in parallel during the run. Thresholds evaluated by a pure module from
  Locust CSV and `docker stats` samples. `reset_learner.sh` gains `CT_SITE_SUFFIX` (default
  `localhost`) so AWS sites can be `learnerN.<suffix>`; existing callers unchanged.
- **D9 Trainer repo.** `trainer/` is already its own git repo with no remote, ignored by the main
  repo. Owner-approved: `gh repo create KanavjeetS/fde-project-trainer --private --source trainer --remote origin --push`.
  Whether `answer_key*.json` is committed there is the owner's call (Q5); recommended yes, because the
  kit's gate is "answer key in a private repo", and today the trainer `.gitignore` excludes it.
- **D10 Course pack.** At repo root `DATA_CREDITS.md` (DESIGN §16 table, licences resolved per
  `docs/DATASETS.md` and G12: CC BY 4.0 for both BPI files). `course/README.md`, `course/MILESTONES.md`
  (DESIGN §14 six weeks, evidence per week), `course/MARKING.md` (100 points, the 50-cap audit rule,
  how hidden-set recall is marked by the trainer), `course/starter.manifest` (keep / stub / drop per
  path). `scripts/make_starter.py` builds `build/starter/` from the manifest: keeps docker, land and
  stage, projection script, workbench shell, public eval cases; replaces learner-built modules (rules
  decision tables, action catalogue bodies, assistant tools and prompts) with stubs and `TODO(learner)`
  tests marked skip. The starter is built locally; publishing it is a cut (owner action later).
- **D11 Cost guard.** `make deploy-stop` stops instances (pays EBS only), `make deploy-destroy`
  (`CONFIRM=yes`) destroys everything except the backups bucket (kept, `prevent_destroy`). Budget alert
  email confirms on first use (SNS sends one subscription email to the owner).

## 3. Layout (new or changed)

```
infra/terraform/
  versions.tf  providers.tf  variables.tf  outputs.tf            # provider aws ~> 6, offline flag
  network.tf  security.tf  iam.tf  compute.tf  storage.tf  ssm.tf  monitoring.tf  budget.tf  oidc.tf
  templates/user_data.sh.tftpl                                   # docker, compose, CloudWatch agent, SSM agent check
  envs/staging/{main.tf, staging.tfvars.example, offline.tfvars}
  .checkov.yaml  .tflint.hcl
infra/deploy/  deploy.sh  host_release.sh  push_secrets.sh  smoke.sh  stop_start.sh
infra/scripts/ proof_hidden.sh  backup_all.sh  restore_rehearsal.sh  provision_learners.sh  reset_learner.sh (suffix only)
scripts/       ci_local.sh  make_starter.py  check_course_pack.py
tests/infra/   test_terraform_plan.py  test_proof_hidden.py  test_restore_scripts.py  test_deploy_scripts.py
tests/load/    locustfile.py  thresholds.py  test_thresholds.py
tests/gate9/   test_gate9.py
course/        README.md  MILESTONES.md  MARKING.md  starter.manifest
DATA_CREDITS.md
docs/evidence/gate9/  G9.*.json and G9.*.md (counts and timings only)
.github/workflows/deploy-staging.yml
```

## 4. Tasks (disjoint files; Haiku writes tests first then code, Sonnet wires and runs, Opus reviews)

Live runs share one 12 GB WSL VM: **only one live stack at a time**, and not while Phases 6 to 8 run
live tests. Wave A tasks are file-disjoint and can run in parallel now.

| Wave | # | Task | Owner | Files (only these) |
| --- | --- | --- | --- | --- |
| A | 9.1 | Proof-run script and its static tests (refuses `controltower`, prints counts only, drops `ct_marking`) | Haiku | `infra/scripts/proof_hidden.sh`, `tests/infra/test_proof_hidden.py` |
| A | 9.2 | Terraform: all modules, offline flag, tfvars, checkov and tflint config | Sonnet | `infra/terraform/**` |
| A | 9.3 | Local CI substitute and the deploy workflow file | Sonnet | `scripts/ci_local.sh`, `.github/workflows/deploy-staging.yml` |
| A | 9.4 | Backup and restore-rehearsal scripts and static tests | Haiku | `infra/scripts/backup_all.sh`, `infra/scripts/restore_rehearsal.sh`, `tests/infra/test_restore_scripts.py` |
| A | 9.5 | Load-test harness, thresholds (pure, tested), site provisioning, `CT_SITE_SUFFIX`, Locust pin | Haiku | `tests/load/*`, `infra/scripts/provision_learners.sh`, `infra/scripts/reset_learner.sh` (suffix lines only), `pyproject.toml` (dev group), `uv.lock` |
| A | 9.6 | Course pack: credits, milestones, marking, manifest, starter builder and checker with tests | Haiku | `DATA_CREDITS.md`, `course/*`, `scripts/make_starter.py`, `scripts/check_course_pack.py`, `tests/test_course_pack.py` |
| B | 9.7 | Terraform plan tests on `terraform show -json` of the offline plan (D4 list) | Haiku | `tests/infra/test_terraform_plan.py` |
| B | 9.8 | Deploy scripts (release tarball, SSM run, secrets push via stdin, smoke, stop/start) and static tests | Sonnet (scripts), Haiku (tests) | `infra/deploy/*`, `tests/infra/test_deploy_scripts.py` |
| B | 9.9 | Makefile and ignore wiring: `proof-hidden tf-check tf-plan-offline tf-plan tf-apply ci-local deploy deploy-stop deploy-start deploy-destroy staging-smoke backup-all restore-rehearsal provision-learners loadtest check-private course-pack gate9`; `.gitignore` (`*.tfplan`, `.terraform.lock.hcl` kept, `build/starter/`) | Sonnet | `Makefile`, `.gitignore`, `infra/README.md` |
| C | 9.10 | Run the hidden proof (needs core stack only) | Sonnet | `trainer/MISS_LOG.md`, `trainer/runs/*` (trainer repo), `docs/evidence/gate9/G9.1.*` |
| C | 9.11 | Run `tf-check`, `tf-plan-offline`, `ci-local` | Sonnet | `docs/evidence/gate9/G9.2-4.*` |
| C | 9.12 | Run backup and restore rehearsal (dev stack stopped) | Sonnet | `docs/evidence/gate9/G9.6.*` |
| C | 9.13 | Provision 5 learner sites, run the local load test | Sonnet | `docs/evidence/gate9/G9.7.*` |
| D | 9.14 | Gate 9 suite (reads evidence; live AWS part behind `CT_GATE9_STAGING=1`; `gh` visibility check) | Haiku | `tests/gate9/*` |
| D | 9.15 | Reviews: security-reviewer on Terraform, IAM, deploy and secrets paths; code-reviewer on scripts and harness; fixes go back to the owning task's files | Opus | none |
| D | 9.16 | Docs: ADR-24 in `docs/DECISIONS.md`; RUNBOOK sections "Restore", "Deploy (AWS)", "Load test", "Proof run"; this plan's as-built section | Haiku writes, Opus reviews | `docs/DECISIONS.md`, `docs/RUNBOOK.md`, `docs/phases/PHASE_9_PLAN.md` |
| E | 9.17 | Trainer private repo (after Q5 yes): create, push, `make check-private` | Sonnet | `trainer/.gitignore` (only if keys are committed), `docs/evidence/gate9/G9.9.*` |
| E | 9.18 | AWS (after Q1 to Q4 yes): owner runs `make tf-plan`, approves the shown plan; `make tf-apply`, `push_secrets`, `deploy`, `staging-smoke`, timed S3 restore; optional 30-site load test in `cohort` topology; then `deploy-stop` or `deploy-destroy` | Sonnet, owner approves each paid step | `docs/evidence/gate9/G9.5.*`, `G9.8.*` |

Order for tomorrow: Wave A in parallel (about 3 h), Wave B (about 1.5 h), Wave C runs one after another
(proof about 45 min, restore about 45 min, load test about 50 min with 5 site resets at about 5.5 min
each, measured 329 s), Wave D (about 1.5 h). Wave E as soon as the owner answers; AWS staging needs
about 1.5 h wall clock (apply 5 min, ERPNext image build on the host 20 to 30 min, data restore,
smoke).

## 5. Stop rules

- **No AWS call of any kind, no `terraform plan` against the real account, no `apply`, no `gh repo
  create`, no push, until the owner says yes in chat** to that step. The real plan output is shown to
  the owner before any apply (EXECUTION_PLAN §5). Agents never read `~/.aws/*`, `.env`, `trainer/.env`
  or `answer_key*.json`; scripts read them, and print nothing secret.
- Free-plan AWS accounts cannot launch `m7i.xlarge`. If the account is on the free plan, use
  `topology = "single"` or stop and ask about upgrading.
- Spend: after any apply, check the next day's cost in Billing; if it exceeds the approved daily
  figure by more than 25 %, `make deploy-stop` and report.
- Hidden set: never tune a rule, tolerance or setting to it; never write hidden cases outside
  `ct_marking`; never upload `ct_marking`, `trainer/` or a hidden key to S3 or any remote other than
  the private trainer repo.
- Restore rehearsal must run in project `ctrestore`; if a script would touch the `ct` volumes, stop.
- Disk: stop when free space under `data/work` falls below 15 GB (as in Phases 3 to 5).
- RAM: one live stack at a time; stop if free memory falls below 1 GB during the load test (the
  harness aborts and records it as a fail).
- Any secret seen in a log, plan JSON, state file, evidence file or command line: stop, rotate it,
  record in ADR-24.
- If the offline plan cannot run without credentials, fall back to `validate` plus checkov, and say
  so in G9.3's evidence; do not create an account to get round it.
- Installing checkov (`uvx`, PyPI) is fine; tflint is a GitHub binary download, so it needs the
  owner's yes (Q8) or is cut.

## 6. Cuts (in this order if time runs out)

1. tflint (checkov and `terraform validate` stay).
2. HTTPS, a domain and per-learner subdomains on AWS (staging stays SSM port-forward only).
3. Backup copy outside the AWS account (DESIGN §12); recorded as open.
4. Publishing the starter repo to GitHub (built and checked locally only).
5. The 30-site AWS load test, if the owner declines (G9.8 OPEN; G9.7 reported as reduced scale).
6. `cohort` topology apply (Terraform written and plan-tested; only `single` applied).
7. External uptime check, Lightsail pilot variant, production path (RDS, ECS): not in Phase 9.

## 7. Owner questions (costs are estimates for ap-south-1, on-demand, from DESIGN §12 and public
price lists; check in the AWS Pricing Calculator before approving)

Unit prices used: `m7i.xlarge` $0.2121/h; `m7i-flex.large` about $0.10/h; EBS gp3 about $0.09/GB-month;
public IPv4 $0.005/h per address while running; S3 Standard about $0.025/GB-month; CloudWatch alarm
$0.10/month each and custom metrics $0.30/month each (first 10 of each free); Budgets free (first two
action-enabled budgets free; ours has no actions); SSM Parameter Store standard and Session Manager
free; NAT gateway $0 (none built; it would be about $1.35/day); data out first 100 GB/month free.

**Q1. AWS account.** Is it on the free plan or the paid plan, and which `aws configure` profile name
should Terraform use? (We have not read `~/.aws`.) The free plan blocks `m7i.xlarge`.

**Q2. Staging spend (pick one).**

| Item | Single (recommended for tomorrow) | Cohort (kit topology) |
| --- | --- | --- |
| EC2 | 1 × m7i-flex.large: $2.42/day | m7i.xlarge $5.09/day + m7i-flex.large $2.42/day = $7.51/day |
| EBS gp3 | 80 GB: $0.24/day | 150 GB + 60 GB: $0.63/day |
| Public IPv4 | 1: $0.12/day | 2: $0.24/day |
| S3 (about 10 GB backups and releases) | about $0.01/day | about $0.01/day |
| CloudWatch (5 alarms per host, 3 agent metrics per host) | $0 within the free 10; at most $0.05/day | at most $0.10/day |
| NAT | none: $0 | none: $0 |
| Budgets, SSM | $0 | $0 |
| **Total running** | **about $2.80/day (about $85/month)** | **about $8.50/day (about $255/month)** |
| Stopped (EBS only) | about $0.24/day | about $0.63/day |
| Destroyed (backups bucket kept) | about $0.01/day | about $0.01/day |

Recommendation: approve **Single** for the staging deploy, run it for the demo day (about $3), then
`deploy-stop`. On a new account the $100 to $200 credits cover this.

**Q3. 30-site load test on AWS?** Cohort ERPNext host for one window of about 6 h (30 site resets at
4 in parallel about 1 h on the faster host, 15 min test, buffer): about $1.30 compute + $0.20 storage
and IPv4 = **about $1.50 to $2**; about $3.50 if it has to move up to `m7i.2xlarge` ($0.4242/h, the
DESIGN fallback). Wall clock 4 to 6 h. Without it, G9.8 stays OPEN and only the 5-site local result
is reported.

**Q4. Budget.** Monthly cap and alert email. Suggested: $50/month for staging (alerts at $25, $40,
$50 actual and $50 forecast). The email gets one SNS confirmation message to click.

**Q5. Private trainer repo.** Approve `gh repo create KanavjeetS/fde-project-trainer --private --source trainer
--remote origin --push` ($0; private repos are free). And: commit `answer_key*.json` into that private
repo (recommended, it is what the gate asks), or keep the keys out of git and only push the code?

**Q6. GitHub Actions billing.** Fix the billing lock (then `deploy-staging.yml` runs for real; private
repos on the Free plan include 2,000 minutes/month), or accept ADR-24's local CI substitute for Gate 9?

**Q7. Hidden seed.** Is `CT_PLANT_SEED_HIDDEN` set in `trainer/.env`, and was the hidden set ever
selected? (We do not read that file; `select` exits 2 if the seed is missing.) $0.

**Q8. tflint download** from its GitHub releases (about 15 MB binary)? Yes, or cut it (checkov covers
the security checks). $0.

**Q9. Inbound access.** None (SSM port forwarding only, recommended), or your public IP/32 for 80/443?
$0 either way.

## 8. As built

Written 19 Dec 2026. Decisions are in ADR-24. **Owner decision: do not deploy and do not spend.**
Track A (local) is built; Track B (AWS) was **NOT RUN**.

Deviations from the plan above:

- **Track B NOT RUN.** G9.5 (staging deployed from CI and smoke-tested), the staging repeat of G9.6
  and G9.8 (30-site load test on AWS) stay **OPEN**. No `terraform apply`, `make deploy` or
  `make staging-smoke` was run. The ready-to-run commands are in `docs/RUNBOOK.md` "Phase 9".
- **Terraform** is written for ap-south-1, validated (`make tf-check`) and planned offline
  (`make tf-plan-offline`, no AWS call). Results: see evidence and `tests/terraform`. The Terraform
  lives in `infra/terraform/` with the staging root in `infra/terraform/envs/staging/`.
- **Load test at reduced scale.** G9.7 is the local 5-site run (`make loadtest SITES=5 USERS=30
  DURATION=10m`). It does not stand in for the 30-site AWS test. Measured figures: see evidence
  (`data/work/loadtest/verdict.json`).
- **CI substitute** as planned: `make ci-local` and `make deploy` refuses without a green record.
  No real GitHub Actions run exists (billing).
- **Private trainer repository.** `KanavjeetS/FDE-trainer`, created and pushed by the lead.
  `make check-private` is the check; result: see evidence.
- **Evidence files.** `docs/evidence/gate9/` did not exist when this section was written, so G9.1
  counts and the G9.6 `elapsed_s` are "see evidence", not restated.
- **Course pack** built by `make course-pack` into `build/starter/`.

Gate 9 summary: Track A built; Track B open by owner decision. Do not describe the project as
deployed.
