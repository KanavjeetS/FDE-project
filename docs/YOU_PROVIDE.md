# What you need to provide

## Before day 1 (blocking)

- [ ] **Laptop:** Docker Desktop (or Docker Engine) with 12 GB+ allotted, 16 GB RAM total, 60 GB free disk; Git; Python 3.12; Node 24 + pnpm; Go 1.26 (for open-foundry's CEL evaluator); `uv`; GitHub CLI `gh`; AWS CLI v2.
- [ ] **Claude Code** installed and logged in, opened in the project repo.
- [ ] **GitHub:** a private repo for this project, plus a fork of `syzygyhack/open-foundry` under your account. Log in with `gh auth login`.
- [ ] **Model access:** a Claude API key (`ANTHROPIC_API_KEY`) or Bedrock access. Run one test call through Bedrock's India inference profile on day 1.
- [ ] **Datasets** in `data/raw/` with this layout (all git-ignored):
  ```
  data/raw/bpi2019/BPI_Challenge_2019.xes          (original log, ~695 MB)
  data/raw/bpi2019_ocel/                           (OCEL conversion zip, extracted)
  data/raw/bpi2019_graph/                          (optional: Neo4j/GraphML)
  data/raw/ocel_sim/                               (Zenodo 13879980 files)
  data/raw/ocel_collection/                        (Zenodo 18333978 files)
  data/raw/ocel_p2p_park/                          (Zenodo 8412920, recommended)
  data/raw/enron_ocel/enron_top_10000.zip          (start small)
  data/raw/gleif/                                  (LEI, relationship, reporting-exception CSV zips)
  ```
- [ ] **Answers to the open decisions:**
  1. Course length, cohort size, team or solo
  2. Order: P2P first, knowledge layer first, or both
  3. Demo deadline
  4. Monthly AWS budget
  5. AGPL-3.0 licence for the course repo: yes or no
  6. Palantir optional week: in or out
  7. Data residency rule (India only or not)

## Before Phase 8 (knowledge layer)

- [ ] Your **synthetic enterprise dataset** and written requirements, covering every source type: database dumps, Excel/CSV, PDFs, images, a folder tree standing in for SharePoint, and S3 objects.
- [ ] Optional: a **Microsoft 365 test tenant** with an Entra app registration (tenant id, client id, secret) and permission `Sites.Selected` or `Sites.Read.All`, for a live SharePoint test. Without it, SharePoint is tested against a mock.
- [ ] 20–50 **real questions** users will ask, with expected answers; these become the retrieval evaluation set.

## Before Phase 9 (AWS)

- [ ] **AWS account** in your name on the paid plan, region `ap-south-1`, with Budgets alerts at 50%, 80% and 100% of your budget.
- [ ] An **IAM user or SSO role** for Claude Code with only what Terraform needs (EC2, S3, SSM, CloudWatch, IAM pass-role for the app). Never root keys.
- [ ] A **domain or subdomain** you control (for example `erp.yourdomain.com`), with DNS access for per-learner subdomains and TLS.
- [ ] An **S3 bucket name** for raw data, snapshots and audit anchoring.

## What Claude Code will ask you to do by hand

- Approve each phase plan and each gate.
- Create keys and paste them into `.env` yourself (Claude Code never handles raw secrets in chat).
- Click through the ERPNext setup wizard once (company, currency, fiscal year) if the scripted setup cannot.
- Approve any AWS change before `terraform apply`.
