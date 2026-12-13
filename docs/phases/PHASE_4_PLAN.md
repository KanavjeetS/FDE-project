# Phase 4 — Logic: plan and build spec

**Status: decided under the owner's delegation** ("decide plan and design questions with your
recommended option and record them"). Every choice is in §2 with its reason; nothing is left open
for the owner. Written by Opus on 13 Dec 2026 for Haiku 5.5 (failing tests first, then code) and
Sonnet (dependencies, Makefile, wiring).

**Sources read:** kit `p2p-control-tower-kit` (CLAUDE.md, DESIGN §4/§6/§8/§10, BUILD_PLAN Phase 4,
EXECUTION_PLAN Phase 4, skills `eval-runner`, `odl-domain-pack`); this repo's `CLAUDE.md`,
`docs/BUILD_PLAN.md` (Gate 4), `docs/ONTOLOGY_REQUIREMENTS.md` (binding), `docs/DECISIONS.md`
(ADR-6, ADR-7, ADR-11, ADR-15, ADR-16), `PHASE_3_PLAN.md`, `PHASE_3_SPEC_LOADER.md`,
`PHASE_3_SPEC_PROJECTION.md` (§0 O1, §2.2 settings, §4.1 reference semantics, §4.3 cases, §11),
`packs/p2p/schema/*.odl`, migrations 0001–0007, `pyproject.toml`, `uv.lock`, `logic/`.

**Binding inputs, in order of precedence:** the owner's ontology document
(`ONTOLOGY_REQUIREMENTS.md`) → owner decision O1 (tolerance €1.00) → PHASE_3_SPEC_PROJECTION §4.1
(rule semantics; the planter's answer key is built from them) → kit DESIGN §6. Where §4.1 is silent
(a document that does not exist yet at the clock, a NULL limit), §3 below decides and §2 records it.
On all 50 public cases (30 planted, 20 controls) the rules here give exactly §4.1's result; §8.4
proves it case by case.

## 0. Prerequisites and what exists

| Item | State (13 Dec 2026) | Needed by |
| --- | --- | --- |
| Gate 3 | Phase 3 in progress on `phase-3` (`d840f7b`); migrations 0001–0007 exist, 0008–0010 are specified | Waves A–C run on the scratch fixture (§7) **before** Gate 3; tasks 4.0, 4.20, 4.22 need Gate 3 data |
| `ont` tables | 0006: all 15 types; `ont.exception` (rule R1–R8 + DQ1, one subject column, status, severity, `value_at_risk_eur`); `ont.supplier.risk_score` (0–100, class `derived`) | everything |
| Settings | `packs/p2p/settings.json` + `ct_loader.settings.RuleSettings` (task 3.9 A1): tolerance €1.00, dup thresholds 0.005 / 30 d / 0.8, split window 7 d, cutover 2018-11-01 | §3 |
| `pg_trgm` | Installed by `infra/postgres/init/001_schemas.sql` | R3 |
| Schemas `feat`, `ops` | Created by the init script; `ops.load_run` in 0007 | 0011 |
| `logic/` | Empty packages `ct_logic`, `ct_conformance` (no dependencies) | all |
| Python packages | `numpy 2.5.5`, `pandas 3.1.2`, `scipy 1.18.1` are already locked; **`zen-engine`, `lightgbm`, `pm4py` are not** | 4.1 (L12) |
| Sim DQ1 rows | Task 3.5 writes 83 `exc.dq1.<invoice key>` rows, `rule_version 'loader-1'`, "Phase 4 owns its status later" | DQ1 adopts them (L9) |

## 1. Scope

**In:** replay clock; `logic/features/*.sql`; Zen decision tables R1–R8 + DQ1 with JSON fixtures;
exceptions keyed by rule + object with a feature snapshot and recommended action; priority and the
per-PO inbox view; supplier risk scorecard (empirical Bayes, snapshot per clock date); LightGBM P50/P90
lead-time model with an embargoed temporal split; SQL Declare checks; pm4py lab in
`logic/conformance`; Gate 4 (learner side in this repo, scoring in the trainer repo).

**Out:** any write to ERPNext (Phase 5, `actions/` only; Phase 4 has no HTTP client at all); workbench
(Phase 6); assistant (Phase 7); pack schema changes (none needed); new datasets; AWS; anything paid.
Learner statuses ASSIGNED / SNOOZED / DISMISSED are set by Phase 6; Phase 4 only respects them.

## 2. Decisions (recorded in ADR-18, task 4.23)

| # | Decision | Choice | Reason |
| --- | --- | --- | --- |
| L1 | Three-way match tolerance | **T = €1.00 absolute** from `packs/p2p/settings.json` via `ct_loader.settings.load()` (env `CT_MATCH_TOLERANCE_EUR` overrides; O1). Fires iff `abs(gap) > T` (1.00 no, 1.01 yes). Passed to the engine as integer cents | Owner decision O1 and the ontology document's ±1; one source of truth shared with the planter; cents make the boundary exact (no float) |
| L2 | Rule semantics | PHASE_3_SPEC_PROJECTION §4.1 verbatim, plus the clock rules of §3.1 for cases §4.1 does not cover | The answer key is built from §4.1; §8.4 shows equality on all 50 public cases |
| L3 | Visibility at the clock | An event is visible iff `occurred_at <= as_of`; a document iff its own time (`posted_at`, `cleared_at`, `created_at`) `<= as_of`. A **cancelled** invoice is ignored at every clock (its final status is used) | §4.1 "cancelled invoices are ignored everywhere"; min-based facts then filter by a simple `<= as_of`, so features stay set-based |
| L4 | Ties | Every time comparison in a rule is strict on the timestamp; equal timestamps never fire a compliance rule (they are DQ1's `TIED`) | §4.1 says so for R2; one rule everywhere is simpler and the planter never creates ties except P-DQ-3 |
| L5 | A later document that is not visible yet | R2: no visible GR counts as "GR after the clearing" (fires); R1 (BPI): needs ≥ 1 visible invoice **and** ≥ 1 visible GR; R4, R5, R7: need the PO-create time visible; R6: a GR or invoice not yet visible counts as "later" | Matches the planter's `knowable_at` (R2 = clear time, R1 = max(GR, invoice), R4/R5 = c); without the R1 rule every "invoice before GR" item (88% of BPI) would fire between invoice and receipt |
| L6 | R1 on the simulated log | Receipt side = Σ GR `value_eur` when every visible GR has a value, else the item's `net_value_eur` (sim GRs have no value). For `_src_system = 'sim'` an invoice with no visible GR fires (`MISSING_GOODS`) | Ontology document rule 3 ("missing goods or differing amounts put the invoice on HOLD"); reproduces the loader's 67 HOLD orders (G4.5) |
| L7 | R3 number similarity | Equal after `lower(btrim())`, **or** equal digit strings after removing every non-digit **and leading zeros** (non-empty), or `similarity(lower(btrim(a)), lower(btrim(b))) >= 0.8` | P-R3-3 ("digits of I0 without leading zeros" vs `INV-001234`) only fires if leading zeros are stripped; change request CR1 aligns the trainer's `rules.py` |
| L8 | R3 entity resolution | Pairs are found on two bases: same `supplier_id` (`SUPPLIER`) and, for different suppliers, same non-NULL `supplier.legal_entity_id` (`ENTITY`). `logic.json` `resolve_entities` (default **true**) lets the table fire on `ENTITY`. Gate 4 runs it once with `false` to log the P-X-1 miss, then with `true` (the fix) | DESIGN §10: P-X-1 is planted to be missed until suppliers are resolved through their LEI; the miss log needs the before and after |
| L9 | Where exceptions live | The object stays `ont.exception` (bridged, unchanged columns, ADR-6). Evidence, priority, clock history and the recommended action go to `ops.exception_detail`; transitions to append-only `ops.exception_event`. Key `exc.<rule lower>.<subject key>` (ADR-16), `_src_system 'ct'`, `_src_record_id '<RULE>.<subject key>'`. The 83 loader DQ1 rows are **adopted** (same key) | No pack change; one open exception per rule per object (DESIGN §4); the loader rows already use this key |
| L10 | Lifecycle | First fire → OPEN. Still firing → status kept, values updated. Not firing any more at the clock, status OPEN/ASSIGNED/SNOOZED → RESOLVED by `engine`. Firing again after an engine RESOLVED → OPEN (REOPENED). DISMISSED and user-RESOLVED are never changed by the engine (values still update) | DESIGN §6 "watch exceptions open and close as the clock advances"; human labels must survive (DESIGN §8 dismiss reasons) |
| L11 | Subject per rule | R1, R2, R4, R6, R7, DQ1 (events) → `po_item`; R3, R8, DQ1 (reused sim IDs) → `invoice` (R3: the later invoice of the pair by `(posted_at, id)`); R5 → `purchase_order` (split: the later PO by `(c, id)`) | The object a person acts on; R3/R8 lead to HoldInvoice; matches the planter's mutation targets |
| L12 | New packages | Add `zen-engine` 2.1.x (MIT; pinned by CLAUDE.md), `lightgbm` 4.x (MIT) to `ct_logic`, `pm4py` 2.7.x (AGPL) to `ct_conformance` only. These are free PyPI packages, not datasets; **no dataset is downloaded**. If the lead counts package installs as downloads, the run uses `--engine reference` (L13) and tasks 4.15–4.16 wait; Gate 4 still runs | CLAUDE.md pins Zen and pm4py and DESIGN names LightGBM; Phase 3 D1 used "downloads" for datasets |
| L13 | Engine and its twin | `zen-engine` evaluates `logic/rules/<rule>.json` (input node → one decision table, hit policy `first` → output node; unary cells only; inputs precomputed: money in cents, booleans, enum strings). `ct_logic.reference` is a Python twin of the nine tables; CI runs every fixture through both, and Gate 4 compares full-data exports of both | Zen evaluates one JSON per call (DESIGN §6); the twin catches table edits that drift and is the fallback of L12 |
| L14 | Rule version | `logic/rules/manifest.json` gives each rule `version` (an integer string) and the file's SHA-256; stored `rule_version = "<RULE>-<version>+<sha256[:8]>"`. A test fails when a file changes without a manifest update | Any flag can be replayed and explained later (DESIGN §6); an unversioned edit cannot slip in |
| L15 | Where thresholds live | Tolerance and R3/split thresholds: `settings.json` (shared with the planter). Severity bands: the Zen tables. Priority, risk weights, model settings: `logic/config/logic.json`. Activity names: `logic/config/activities.json` | Each number in one place; the decision tables stay the editable rule surface (DESIGN §8 admin) |
| L16 | Severity bands | R1 gap, R6 impact: ≥ €1,000 HIGH, ≥ €100 MEDIUM, else LOW. R2: value ≥ €10,000 HIGH, ≥ €1,000 MEDIUM. R3: exact number and amount HIGH, else MEDIUM (DESIGN). R4, R8: ≥ 30 days HIGH, ≥ 7 MEDIUM. R5: no / system approver HIGH; excess ≥ €10,000 HIGH, ≥ €1,000 MEDIUM, > 0 LOW; split MEDIUM. R7: REJECTED HIGH, AFTER_PO / NOT_APPROVED MEDIUM, NONE LOW. DQ1: LOW (reused sim ID MEDIUM, as the loader set it) | DESIGN §6 "severity drivers"; round numbers a reviewer can check |
| L17 | Priority | `priority = value_at_risk_eur × w_severity × w_rule × 0.5 ^ (age_days / 30)`; `w_severity` HIGH 3, MEDIUM 2, LOW 1; `w_rule` 1, DQ1 0.1; `age_days = max(0, (ref − evidence_at) / 86400 s)`, `ref = least(as_of, data_end)`; NULL value → 0; rounded half-up to 4 dp. Inbox groups by PO: `group_priority = Σ priority` of the PO's OPEN and ASSIGNED exceptions, ties by `po_id` | DESIGN §6 formula; `ref` keeps the `end` clock from decaying every score to 0 |
| L18 | Clock | One row `ops.clock` (`as_of`, mode `FROZEN`/`STEPPING`, step). `end` = `9999-12-31T23:59:59Z`; `cutover` = settings cutover. A run fully recomputes features at its `as_of` (no incremental state), so results depend only on (data, `as_of`, rule versions, settings) | Determinism (Gate 4); a clock can be frozen, advanced or rewound |
| L19 | Item facts cache | `feat.item_facts` holds clock-independent per-item first times; rebuilt only when the data fingerprint (count and an order-free hash sum per `ont` table, incl. the two price columns and `event_object`) changes | First times are minima, so "first at the clock" = the stored minimum if `<= as_of`, else NULL; planting changes `_ont_hash` but not `_load_id`, so the fingerprint uses content |
| L20 | Feature provenance | Each exception's snapshot carries `feature_classes` (feature → class, read from `ont.property` for its source column) and `relies_on_synthetic` (any `synthetic` or `assigned_for_teaching`). New `feat.property` catalogs every column of the new `feat`/`ops` tables (class `derived`) | "Provenance on every field"; the assistant (Phase 7) must label synthetic facts |
| L21 | Recommended action | Stored per exception, never executed: R1 and R3 → `HoldInvoice` on the latest visible unpaid SUBMITTED invoice of the item (R3: the subject invoice); R2, R4, R6 → `OpenSupplierQuery`; R5 → `ApprovePurchaseOrder` (re-route); R7, R8, DQ1 → none | Ontology document rule 3 maps R1 to HoldInvoice; Phase 5 executes through `actions/` |
| L22 | R5 split | Two APPROVED POs with the same supplier and the same non-NULL creator, `abs(order_date difference) <= 7` days, each `<=` its own approver's limit, `sum > greatest(limit_a, limit_b)`; one R5 exception on the later PO; over-limit reasons win over split on the same PO | §4.1 "the approver's limit" is singular; with one approver (P-X-3, C-R5-2) both readings agree; `greatest` avoids flagging a split one approver could have signed whole |
| L23 | R7 on the simulated log | BPI: §4.1. Sim (has real approvals): the requisitions linked by `purchase_requisition.purchase_order_id`; OK iff one is APPROVED and created at or before c; else REJECTED if all visible ones are REJECTED, AFTER_PO if all are after c, NOT_APPROVED otherwise; none visible → NONE | §4.1's "existing counts as approved" is stated for BPI only; the document's rule 1 asks for an approved requisition |
| L24 | Material with no type | `po_item.material_id` NULL (no spend text) → not a service item | §4.1 excludes only `Service`; unknown is not evidence of a service |
| L25 | Declare checks | SQL checks D1–D7 (§3.11) write `feat.conformance_violation` for the PO page; they are **not** exceptions | R2 and R4 already raise the compliance flags; a second exception for the same fact would double the inbox |
| L26 | Supplier risk | Scorecard of §3.12: 13 factors, weights sum to 100, rates smoothed with prior strength k = 100 around the population rate; score in [0, 100] (2 dp) with bands GREEN < 30 ≤ AMBER < 60 ≤ RED. Written to `ont.supplier.risk_score` (class `derived`) and snapshotted per `as_of` in `feat.supplier_risk` | DESIGN §6; k = 100 makes a 500-PO supplier at 3% outrank a 1-PO supplier with one bad PO when the population rate is 1% (§8.3 test) |
| L27 | Lead-time model | §3.13: train on BPI items created 2018-01-01 to 2018-07-01, embargo = ceil(train P90) days, test from max(2018-09-01, 2018-07-01 + embargo); 180-day follow-up; LightGBM quantile, single-threaded, deterministic; ships only if pinball loss beats the supplier-median baseline at both P50 and P90 | DESIGN §6 validation protocol; deterministic flags make two trainings byte-equal |
| L28 | pm4py lab | `ct_conformance.lab` only (AGPL boundary): token replay of the top variants per flow against four hand-built reference nets, alignments per variant with a 10 s limit; report to `data/work/conformance/`; not part of any gate | DESIGN §6 and ADR-5; labs are teaching material, not controls |
| L29 | Database role | New `ct_logic` (NOLOGIN; `ct_app` gets it `WITH INHERIT FALSE, SET TRUE`): SELECT on `ont`; INSERT/UPDATE on `ont.exception`; UPDATE of `risk_score` and bookkeeping on `ont.supplier`; full rights on its `feat` tables; no DELETE on `ont`, none on `ops.exception_event`, nothing on `trainer` | ADR-11/15 pattern; the planted answer stays invisible to the engine |
| L30 | Migration number | `0011_logic.sql` (0008–0010 belong to Phase 3) | Ordered apply by `make db-migrate` |
| L31 | Gate 4 scoring | The learner side exports the exception state to `data/work/logic/exceptions-<as_of>.jsonl`; the trainer repo's new `ct_trainer.score` reads it with the answer key and prints counts only. Matching (§9.2) is by the items and POs the case's targets touch | The answer key never enters this repo (D7); `ct_logic` never reads `trainer` |
| L32 | Volume | No rule semantics change to meet the inbox target (< 200 open PO groups per analyst; `analysts` = 5 in `logic.json`). The report states the number; tuning (Opus, ADR-18) may change only priority weights and the inbox filter | §4.1 is binding; volume is a presentation problem (DESIGN §6) |
| L33 | Money | Nothing costs money: no AWS, no paid service; all work local | Lead constraint; D14 of Phase 3 |

## 3. Rule reference (the build follows this section exactly)

### 3.1 Common definitions

- `as_of`: the run's clock (timestamptz, UTC). `T` = tolerance in cents (`100` by default).
- **Item events:** `ont.process_event` rows joined through `ont.event_object` with `qualifier = 'item'`
  and `object_key = <po_item id>`. Ordered by `(occurred_at, id)`.
- **Activity roles** (`logic/config/activities.json`; names checked against the data by task 4.0, an
  unknown name is a `ConfigError` in the live test):

| Role | BPI | Sim |
| --- | --- | --- |
| `po_create` | `Create Purchase Order Item` | the sim activities starting `Create PO` (exact list from 4.0) |
| `approval` | `Change Approval for PO` | — |
| `price_change` | `Change Price` | — |
| `vendor_invoice` | `Vendor creates invoice` | — |
| `invoice` | `Record Invoice Receipt` | `Receive Invoice` |
| `clear` | `Clear Invoice`, `Remove Payment Block` | — (sim payments are read from `ont.payment`) |
| `pr_create` | `Create Purchase Requisition Item` | — |
| `debit_memo` | `Vendor creates debit memo` | — |
| `cancel` | `Delete Purchase Order Item`, `Cancel Invoice Receipt` | — |
| `payment_block` | `Set Payment Block` | — |

- **`feat.item_facts`** (one row per `ont.po_item`, clock-independent, L19). Columns and definitions:

| Column | Definition |
| --- | --- |
| `item_id`, `po_id`, `supplier_id`, `src_system`, `flow_type`, `spend_area`, `net_value_eur`, `quantity` | from `po_item` and its `purchase_order` (`supplier_id` of the PO; `src_system` = `po_item._src_system`) |
| `item_type` | `material.item_type` via `po_item.material_id`; NULL when no material |
| `c_at`, `c_event` | first item event with role `po_create`, by `(occurred_at, id)` |
| `po_c_at` | `min(c_at)` over the PO's items; NULL → `purchase_order.order_date` at 00:00Z |
| `approval_first_at` | min `occurred_at` of item events with role `approval` |
| `gr_first_at` | min `goods_receipt.posted_at` of the item |
| `inv_first_at` | min `invoice.posted_at` of the item's non-cancelled invoices |
| `clear_first_at`, `clear_first_ref` | earliest of (item events with role `clear`; `payment.cleared_at` of payments of the item's non-cancelled invoices), by `(time, ref)`; ref = event id or payment id |
| `r4_ev_at`, `r4_ev_ref`, `r4_ev_tsq` | earliest by `(time, ref)` of: item events with role `vendor_invoice` (time = `occurred_at`, ref = event id, tsq = its `ts_quality`); non-cancelled invoices of the item (time = `posted_at`, ref = the invoice's own event: the earliest event linked with `qualifier = 'invoice'` whose activity has role `invoice`, tsq = that event's `ts_quality`) |
| `pre2018_first_at`, `future_first_at`, `tied_first_at` | min `occurred_at` of item events with that `ts_quality` |
| `pr_id`, `pr_created_at`, `pr_status` | BPI only: `purchase_requisition` with `po_item_id = item_id`; NULL otherwise |
| `n_price_change` | count of item events with role `price_change` (all, for risk) |

`feat.build` stores `data_fingerprint`, `data_end` (`max(occurred_at)` of `ts_quality = 'OK'` events)
and `built_at`. `vis(x)` below means `x IS NOT NULL AND x <= as_of`.

### 3.2 R1 — three-way match (subject `po_item`)

Feature SQL `logic/features/r1_match.sql` (params `as_of`):

```sql
WITH inv AS (
    SELECT po_item_id, sum(amount_eur) AS inv_sum, count(*) AS n_inv, max(posted_at) AS last_inv_at
    FROM ont.invoice WHERE status <> 'CANCELLED' AND posted_at <= %(as_of)s GROUP BY po_item_id
), gr AS (
    SELECT po_item_id, sum(value_eur) AS gr_sum, count(*) AS n_gr, count(value_eur) AS n_gr_valued,
           max(posted_at) AS last_gr_at
    FROM ont.goods_receipt WHERE posted_at <= %(as_of)s GROUP BY po_item_id
)
SELECT f.item_id, f.po_id, f.supplier_id, f.src_system, f.flow_type, f.net_value_eur,
       inv.inv_sum, inv.n_inv, coalesce(gr.n_gr, 0) AS n_gr,
       CASE WHEN coalesce(gr.n_gr, 0) > 0 AND gr.n_gr_valued = gr.n_gr THEN gr.gr_sum
            ELSE f.net_value_eur END AS receipt_eur,
       inv.last_inv_at, gr.last_gr_at
FROM feat.item_facts f JOIN inv ON inv.po_item_id = f.item_id
LEFT JOIN gr ON gr.po_item_id = f.item_id
ORDER BY f.item_id
```

Candidate: `gap = inv_sum − receipt_eur` (Decimal); inputs `flow_type`, `n_inv`, `n_gr`,
`missing_goods_rule = (src_system == 'sim')`, `abs_gap_cents = cents(abs(gap))`,
`excess_cents = abs_gap_cents − T`. `value_at_risk = abs(gap)`, except `MISSING_GOODS`: `inv_sum`;
recommended action `HoldInvoice` on the target from `open_invoice_targets.sql` (latest visible
SUBMITTED invoice of the item with `outstanding_eur > 0`, by `(posted_at, id)`; none → no action); `evidence_at =
max(last_inv_at, last_gr_at)` (NULLs ignored); evidence: invoice ids and GR ids of the item visible at
`as_of` (second query `r1_docs.sql`, same file family, only for fired items). Feature classes:
`inv_sum` ← `invoice.amount_eur`, `receipt_eur` ← `goods_receipt.value_eur` (sim: `po_item.net_value_eur`).

| # | flow_type | n_inv | n_gr | missing_goods_rule | excess_cents | abs_gap_cents | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | | `<= 0` | | | | | false | NONE | NO_INVOICE |
| 2 | `"TWO_WAY", "CONSIGNMENT"` | | | | | | false | NONE | SKIPPED_FLOW |
| 3 | | | `<= 0` | `true` | | | true | HIGH | MISSING_GOODS |
| 4 | | | `<= 0` | | | | false | NONE | AWAITING_GR |
| 5 | | | | | `<= 0` | | false | NONE | WITHIN_TOLERANCE |
| 6 | | | | | | `>= 100000` | true | HIGH | GAP |
| 7 | | | | | | `>= 10000` | true | MEDIUM | GAP |
| 8 | | | | | | | true | LOW | GAP |

### 3.3 R2 — paid or unblocked before receipt (subject `po_item`)

SQL `r2_paid_before_gr.sql`: rows of `feat.item_facts` with `vis(clear_first_at)`, plus
`clear_before_gr = NOT vis(gr_first_at) OR clear_first_at < gr_first_at`, `is_service =
coalesce(item_type = 'Service', false)`, and `value_eur = coalesce(nullif(Σ amount_eur of the item's
non-cancelled invoices with posted_at <= as_of, 0), net_value_eur)`. Inputs: `flow_type`, `is_service`,
`clear_visible` (true), `clear_before_gr`, `value_cents`. `evidence_at = clear_first_at`; evidence
`clear_first_ref`, GR id of `gr_first_at` if visible.

| # | clear_visible | flow_type | is_service | clear_before_gr | value_cents | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `false` | | | | | false | NONE | NO_CLEARING |
| 2 | | `"TWO_WAY", "CONSIGNMENT"` | | | | false | NONE | SKIPPED_FLOW |
| 3 | | | `true` | | | false | NONE | SERVICE_ITEM |
| 4 | | | | `false` | | false | NONE | RECEIPT_FIRST |
| 5 | | | | | `>= 1000000` | true | HIGH | PAID_BEFORE_GR |
| 6 | | | | | `>= 100000` | true | MEDIUM | PAID_BEFORE_GR |
| 7 | | | | | | true | LOW | PAID_BEFORE_GR |

### 3.4 R3 — duplicate invoice (subject: the later invoice)

SQL `r3_dup_pairs.sql`, params `as_of`, `amount_rel` (0.005), `window_days` (30), `trigram_min`
(0.8). Two `UNION ALL` branches with the same select list; never one join with `OR` on the supplier:

```sql
WITH inv AS (
    SELECT i.id, i.supplier_id, s.legal_entity_id, i.amount_eur, i.posted_at, i.po_item_id,
           lower(btrim(i.supplier_invoice_no)) AS no_norm,
           ltrim(regexp_replace(i.supplier_invoice_no, '[^0-9]', '', 'g'), '0') AS no_digits
    FROM ont.invoice i JOIN ont.supplier s ON s.id = i.supplier_id
    WHERE i.status <> 'CANCELLED' AND i.posted_at <= %(as_of)s
      AND i.supplier_invoice_no IS NOT NULL AND i.amount_eur > 0
), pairs AS (
    SELECT 'SUPPLIER' AS basis, a.*, b.* ...      -- a, b columns aliased a_*, b_*
    FROM inv a JOIN inv b ON b.supplier_id = a.supplier_id
    WHERE <PAIR>
    UNION ALL
    SELECT 'ENTITY', ...
    FROM inv a JOIN inv b ON b.legal_entity_id = a.legal_entity_id AND b.supplier_id <> a.supplier_id
    WHERE <PAIR>
)
SELECT ..., (a_no_norm = b_no_norm) AS number_exact, (a_amount = b_amount) AS amount_exact,
       round(similarity(a_no_norm, b_no_norm)::numeric, 4) AS trigram
FROM pairs ORDER BY b_id, a_posted_at, a_id
```

`<PAIR>` = `(a.posted_at, a.id) < (b.posted_at, b.id) AND b.posted_at <= a.posted_at + make_interval(days
=> %(window_days)s) AND abs(a.amount_eur - b.amount_eur) <= %(amount_rel)s * greatest(a.amount_eur,
b.amount_eur) AND (a.no_norm = b.no_norm OR (a.no_digits <> '' AND a.no_digits = b.no_digits) OR
similarity(a.no_norm, b.no_norm) >= %(trigram_min)s)`. The entity branch's `legal_entity_id` is non-NULL
by the join. Migration 0011 adds index `invoice_supplier_posted_idx (supplier_id, posted_at)`.

Inputs: `basis`, `resolve_entities` (logic.json), `number_exact`, `amount_exact`. Several partners for
one subject: keep the fired candidate with the highest severity, then the earliest partner by
`(posted_at, id)` (`rank`). `value_at_risk = b.amount_eur`; `evidence_at = b.posted_at`; evidence:
partner id, basis, both numbers, trigram. Classes: `supplier_invoice_no` (synthetic), `amount_eur`
(observed), `legal_entity_id` (assigned_for_teaching).

| # | basis | resolve_entities | number_exact | amount_exact | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `"ENTITY"` | `false` | | | false | NONE | ENTITY_NOT_RESOLVED |
| 2 | | | `true` | `true` | true | HIGH | EXACT |
| 3 | | | | | true | MEDIUM | FUZZY |

### 3.5 R4 — PO after invoice (subject `po_item`)

SQL `r4_po_after_invoice.sql`: item facts with `vis(c_at)` and `r4_ev_at IS NOT NULL`. Inputs:
`c_visible` (true), `evidence_before_c = r4_ev_at < c_at`, `evidence_ts_ok = (r4_ev_tsq = 'OK')`,
`days_before = floor(extract(epoch FROM c_at − r4_ev_at) / 86400)::int` (0 when not before).
`value_at_risk = net_value_eur`; `evidence_at = c_at`; evidence `r4_ev_ref`, `c_event`.

| # | c_visible | evidence_before_c | evidence_ts_ok | days_before | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `false` | | | | false | NONE | PO_NOT_YET |
| 2 | | `false` | | | false | NONE | PO_FIRST |
| 3 | | | `false` | | false | NONE | ROUTED_TO_DQ1 |
| 4 | | | | `>= 30` | true | HIGH | INVOICE_BEFORE_PO |
| 5 | | | | `>= 7` | true | MEDIUM | INVOICE_BEFORE_PO |
| 6 | | | | | true | LOW | INVOICE_BEFORE_PO |

### 3.6 R5 — approval limit (subject `purchase_order`)

SQL `r5_approval.sql`: APPROVED POs with `vis(po_c_at)` (from `item_facts`, one value per PO) joined to
the approver (`LEFT JOIN ont.employee`). Per PO: `approver_missing = approved_by_id IS NULL`,
`approver_system = coalesce(e.is_system_actor, false)`, `over_cents = cents(grand_total_eur −
approval_limit_eur)` when the approver exists, is not a system actor and has a limit, else 0 (L22:
limit unknown never fires). Split part (same file, second CTE): pairs `a, b` of APPROVED POs, both
visible, same `supplier_id`, same non-NULL `created_by_id`, `(a.po_c_at, a.id) < (b.po_c_at, b.id)`,
`abs(b.order_date − a.order_date) <= %(split_window_days)s`, both approvers present, not system, with
limits, `a.grand_total_eur <= lim_a`, `b.grand_total_eur <= lim_b`, `a.total + b.total >
greatest(lim_a, lim_b)`; `split_pair = true` on `b`, partner = earliest `a`. Inputs: `approver_missing`,
`approver_system`, `over_cents`, `split_pair`. `value_at_risk`: missing/system → total; over → total −
limit; split → `a.total + b.total − greatest(lim_a, lim_b)`. `evidence_at = po_c_at` of the subject.
Classes: `approved_by_id` (assigned_for_teaching), `approval_limit_eur` (synthetic), `grand_total_eur`
(derived).

| # | approver_missing | approver_system | over_cents | split_pair | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `true` | | | | true | HIGH | NO_APPROVER |
| 2 | | `true` | | | true | HIGH | SYSTEM_APPROVER |
| 3 | | | `>= 1000000` | | true | HIGH | OVER_LIMIT |
| 4 | | | `>= 100000` | | true | MEDIUM | OVER_LIMIT |
| 5 | | | `> 0` | | true | LOW | OVER_LIMIT |
| 6 | | | | `true` | true | MEDIUM | SPLIT |
| 7 | | | | | false | NONE | WITHIN_LIMIT |

### 3.7 R6 — price raised after approval (subject `po_item`)

SQL `r6_price_change.sql`: per item, its events with role `price_change`, `occurred_at <= as_of`,
`price_before_eur` and `price_after_eur` and `quantity` not NULL, and `approval_first_at <
occurred_at`, `(gr_first_at IS NULL OR occurred_at < gr_first_at)`, `(inv_first_at IS NULL OR
occurred_at < inv_first_at)` (a not-yet-visible GR or invoice is necessarily later, L5).
`impact_cents = cents((price_after − price_before) × quantity)` per event. Aggregate per item:
`max_impact_cents`, `value_at_risk = Σ positive impacts` (EUR), `evidence_at` = `occurred_at` of the
max-impact event (ties: earliest `(occurred_at, id)`), evidence: qualifying event ids with before/after.
Inputs: `max_impact_cents`, `excess_cents = max_impact_cents − T`. Classes: prices (synthetic),
`quantity` (synthetic).

| # | excess_cents | max_impact_cents | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- |
| 1 | `<= 0` | | false | NONE | WITHIN_TOLERANCE |
| 2 | | `>= 100000` | true | HIGH | PRICE_UP_AFTER_APPROVAL |
| 3 | | `>= 10000` | true | MEDIUM | PRICE_UP_AFTER_APPROVAL |
| 4 | | | true | LOW | PRICE_UP_AFTER_APPROVAL |

### 3.8 R7 — order without an approved requisition (subject `po_item`)

SQL `r7_requisition.sql`: item facts with `vis(c_at)`. `pr_state`:
- BPI: `NONE` if `NOT vis(pr_created_at)`; else `REJECTED` if `pr_status = 'REJECTED'`; else `AFTER_PO` if
  `pr_created_at > c_at`; else `OK`.
- Sim (L23): over `purchase_requisition` rows with `purchase_order_id = po_id` and `vis(created_at)`:
  none → `NONE`; any `status = 'APPROVED' AND created_at <= c_at` → `OK`; all REJECTED → `REJECTED`;
  all `created_at > c_at` → `AFTER_PO`; else `NOT_APPROVED`.

Inputs `c_visible` (true), `pr_state`. `value_at_risk = net_value_eur`; `evidence_at` = `c_at` for
`NONE`/`REJECTED`/`NOT_APPROVED`, `greatest(c_at, pr_created_at)` for `AFTER_PO`.

| # | c_visible | pr_state | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- |
| 1 | `false` | | false | NONE | PO_NOT_YET |
| 2 | | `"OK"` | false | NONE | APPROVED_REQUISITION |
| 3 | | `"REJECTED"` | true | HIGH | REJECTED |
| 4 | | `"AFTER_PO"` | true | MEDIUM | CREATED_AFTER_PO |
| 5 | | `"NOT_APPROVED"` | true | MEDIUM | NOT_APPROVED |
| 6 | | `"NONE"` | true | LOW | NO_REQUISITION |
| 7 | | | false | NONE | UNKNOWN_STATE |

### 3.9 R8 — paid after the due date (subject `invoice`)

SQL `r8_late_payment.sql`: payments with `cleared_at <= as_of` of non-cancelled invoices with
`due_date` not NULL; per invoice `late_days = max((p.cleared_at AT TIME ZONE 'UTC')::date − i.due_date)`.
Inputs: `late_days`. `value_at_risk = i.amount_eur`; `evidence_at` = `cleared_at` of the first payment
with the max `late_days`; evidence payment ids, due date. Classes: `due_date` (derived from synthetic
terms), `cleared_at` (observed).

| # | late_days | → fire | severity | reason |
| --- | --- | --- | --- | --- |
| 1 | `<= 0` | false | NONE | ON_TIME |
| 2 | `>= 30` | true | HIGH | PAID_LATE |
| 3 | `>= 7` | true | MEDIUM | PAID_LATE |
| 4 | | true | LOW | PAID_LATE |

### 3.10 DQ1 — data quality (subject `po_item`, or `invoice` for reused sim IDs)

SQL `dq1_quality.sql`, two branches:
1. `EVENT_TS`: item facts where any of `pre2018_first_at`, `future_first_at`, `tied_first_at` is
   visible; `worst_quality` = `PRE_2018` if `vis(pre2018_first_at)`, else `FUTURE` if
   `vis(future_first_at)`, else `TIED`. `evidence_at` = that first time; evidence: the ids of the item's
   visible non-OK events (max 20, by `(occurred_at, id)`) and their count. `value_at_risk = net_value_eur`.
2. `REUSED_ID`: sim invoices (`_src_system = 'sim'`, `posted_at <= as_of`) whose source invoice id
   `split_part(_src_record_id, '.', 1)` is shared by another sim invoice row. `value_at_risk =
   amount_eur`; `evidence_at = posted_at`.

| # | kind | worst_quality | → fire | severity | reason |
| --- | --- | --- | --- | --- | --- |
| 1 | `"REUSED_ID"` | | true | MEDIUM | REUSED_SOURCE_ID |
| 2 | | `"PRE_2018"` | true | LOW | TS_PRE_2018 |
| 3 | | `"FUTURE"` | true | LOW | TS_FUTURE |
| 4 | | `"TIED"` | true | LOW | TS_TIED |
| 5 | | | false | NONE | OK |

R4's `ROUTED_TO_DQ1` needs no extra code: the evidence event is non-OK, so branch 1 fires on the item.

### 3.11 Declare checks (feature only, L25)

`logic/features/declare_checks.sql` (BPI items, events visible at `as_of`) inserts one row per
violation into `feat.conformance_violation (item_id, check_id, as_of, run_id, evidence jsonb)` after
deleting the previous rows:

| Check | Flows | Violated when |
| --- | --- | --- |
| D1 existence | all | no `po_create` event |
| D2 precedence | THREE_WAY_* | a `Clear Invoice` event with no earlier `Record Goods Receipt` |
| D3 precedence | THREE_WAY_INV_AFTER_GR | a `Record Invoice Receipt` with no earlier `Record Goods Receipt` |
| D4 absence | TWO_WAY | any `Record Goods Receipt` |
| D5 absence | CONSIGNMENT | any `Record Invoice Receipt` |
| D6 precedence | all | `pr_create` exists and is not before the first `po_create` |
| D7 not-succession | all | a `Clear Invoice` after a `Delete Purchase Order Item` |

"Earlier" is strict on `occurred_at` (L4).

### 3.12 Supplier risk scorecard (L26)

Inputs at `as_of` (`logic/features/risk_inputs.sql`, one row per supplier, both sources). Items = the
supplier's items with `vis(c_at)`.

| Factor (weight) | Events / opportunities, or value |
| --- | --- |
| `lead_ratio` (10) | per item with `vis(gr_first_at)` and `c_at`: `lead = (gr_first_at − c_at)` days (≥ 0 only); area median = median lead of all suppliers' items of the same `spend_area` (NULL → global); supplier ratio = median of `lead / area_median` (area median > 0); shrunk `(n·ratio + 10·1) / (n + 10)`; score `clamp(shrunk − 1, 0, 1)` |
| `late_share` (15) | items with `vis(gr_first_at)` and `promised_date`: late = GR date > promised date |
| `mismatch` (12) | R1 exceptions not RESOLVED / three-way items with ≥ 1 visible invoice and GR |
| `duplicate` (12) | R3 exceptions not RESOLVED / visible non-cancelled invoices |
| `debit_memo` (6) | items with a visible `debit_memo` event / items |
| `price_change` (7) | items with a visible `price_change` event / items |
| `cancellation` (6) | items with a visible `cancel` event / items |
| `payment_block` (6) | items with a visible `payment_block` event / items |
| `after_the_fact` (6) | R4 exceptions not RESOLVED / items |
| `lei_status` (6) | 1 if `legal_entity.status` in (LAPSED, RETIRED, ANNULLED) else 0 |
| `parent_foreign` (5) | 1 if the parent entity's `jurisdiction` differs from the entity's |
| `repex` (5) | 1 if `reporting_exceptions` has reason `NATURAL_PERSONS` or `NON_PUBLIC`; 0.4 for any other exception; else 0 |
| `chain` (4) | ancestors via `parent_id` (recursive): ≥ 2 → 1, 1 → 0.5, 0 → 0 |

Rate factors: `m = Σ events / Σ opportunities` over all suppliers (0 if Σ opp = 0); `α = m·100`,
`β = (1 − m)·100`; `r = (e + α) / (n + α + β)`; factor score `clamp((r / m − 1) / 2, 0, 1)` (0 when
`m = 0`). Contribution = `round_half_up(weight × factor score, 2)`; score = Σ contributions; band RED
≥ 60, AMBER ≥ 30, else GREEN. No legal entity → ownership factors 0 and `inputs.lei = null`. Risk reads
R1/R3/R4 states from `ont.exception` after this run's exception step.

### 3.13 Lead-time model (L27)

Dataset (`leadtime_dataset.sql` + `leadtime/dataset.py`): BPI items, flow THREE_WAY_* or CONSIGNMENT,
no `cancel` event, `c_at` and its event `ts_quality = 'OK'`, `c_at >= 2018-01-01`. Target `lead_days =
(gr_first_at − c_at)` in days (float, 4 dp) when the first GR event is OK and `0 <= lead_days <= 180`;
excluded and counted: no GR within 180 days (`censored`), negative lead (`gr_before_po`), bad
timestamps (`bad_ts`), `c_at + 180 d > data_end` (`no_follow_up`). Features, all known at `c_at`:
`spend_area` (category), `flow_type` (category), `doc_type` (category), `value_band` (0: < 100, 1: <
1k, 2: < 10k, 3: < 100k, 4: ≥ 100k EUR), `month` (1–12), `sup_n_prior` and `sup_median_prior`: the
supplier's items whose first GR happened **strictly before** this item's `c_at` (computed in Python
by one pass in `(time, key)` order with a per-supplier sorted list; NULL median when none).
Split: train `c_at ∈ [2018-01-01, 2018-07-01)`; `E = ceil(P90 of train lead)`; test `c_at >=
max(2018-09-01, 2018-07-01 + E days)`. Models: `lightgbm.LGBMRegressor(objective="quantile",
alpha=0.5|0.9, n_estimators=300, learning_rate=0.05, num_leaves=31, min_child_samples=50,
deterministic=True, force_row_wise=True, n_jobs=1, random_state=20261213, verbose=-1)`, categories as
sorted codes. Baseline P50 = `sup_median_prior`, else the train median of the spend area, else the
global train median; baseline P90 likewise with the train 90th percentile per supplier/area/global.
Metrics: mean pinball loss at 0.5 and 0.9, P90 coverage, precision of the top 10% by P90 against the
synthetic late label (`first GR date > promised_date`). `shipped = pinball50 < base50 AND pinball90 <
base90`. Outputs `data/work/models/leadtime-<version>/` (`p50.txt`, `p90.txt`, `report.json`,
`SHA256SUMS`); predictions for open items at `as_of` into `feat.lead_time_pred` only when shipped.

## 4. Migration `infra/postgres/migrations/0011_logic.sql` (task 4.2; idempotent, 0006 header style)

```sql
-- Phase 4: the logic layer (DESIGN §6; PHASE_4_PLAN §4). Role ct_logic, feature tables, the replay
-- clock, logic runs, exception evidence and history, the feature catalog and the per-PO inbox.
-- Idempotent. ct_logic never deletes from ont and has no right on schema trainer.

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_logic') THEN CREATE ROLE ct_logic NOLOGIN; END IF;
END $$;
ALTER ROLE ct_logic NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_logic TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 1. Clock and runs
CREATE TABLE IF NOT EXISTS ops.clock (
    id             text NOT NULL,
    as_of          timestamptz NOT NULL,
    mode           text NOT NULL,
    step_seconds   integer NOT NULL DEFAULT 604800,
    updated_run_id text,
    updated_at     timestamptz NOT NULL,
    CONSTRAINT clock_pkey PRIMARY KEY (id),
    CONSTRAINT clock_id_check CHECK (id = 'main'),
    CONSTRAINT clock_mode_check CHECK (mode IN ('FROZEN', 'STEPPING')),
    CONSTRAINT clock_step_check CHECK (step_seconds > 0)
);
CREATE TABLE IF NOT EXISTS ops.logic_run (
    run_id           text NOT NULL,
    as_of            timestamptz NOT NULL,
    engine           text NOT NULL,
    rules            jsonb NOT NULL,          -- {"R1": "R1-1+ab12cd34", ...}
    settings         jsonb NOT NULL,          -- tolerance_cents, dup thresholds, resolve_entities, config sha256
    data_fingerprint text NOT NULL,
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    status           text NOT NULL,
    counts           jsonb NOT NULL DEFAULT '{}'::jsonb,
    export_sha256    text,
    CONSTRAINT logic_run_pkey PRIMARY KEY (run_id),
    CONSTRAINT logic_run_id_check CHECK (run_id ~ '^logic-[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$'),
    CONSTRAINT logic_run_engine_check CHECK (engine IN ('zen', 'reference')),
    CONSTRAINT logic_run_status_check CHECK (status IN ('running', 'ok', 'failed')),
    CONSTRAINT logic_run_fp_check CHECK (data_fingerprint ~ '^[0-9a-f]{64}$'),
    CONSTRAINT logic_run_export_check CHECK (export_sha256 IS NULL OR export_sha256 ~ '^[0-9a-f]{64}$')
);

-- 2. Features
CREATE TABLE IF NOT EXISTS feat.build (
    name             text NOT NULL,           -- 'item_facts'
    data_fingerprint text NOT NULL,
    data_end         timestamptz NOT NULL,
    rows_out         integer NOT NULL,
    built_at         timestamptz NOT NULL,
    CONSTRAINT build_pkey PRIMARY KEY (name)
);
CREATE TABLE IF NOT EXISTS feat.item_facts (
    item_id text NOT NULL, po_id text NOT NULL, supplier_id text NOT NULL, src_system text NOT NULL,
    flow_type text NOT NULL, item_type text, spend_area text, net_value_eur numeric(18,2) NOT NULL,
    quantity integer, promised_date date,
    c_at timestamptz, c_event text, po_c_at timestamptz, approval_first_at timestamptz,
    gr_first_at timestamptz, inv_first_at timestamptz,
    clear_first_at timestamptz, clear_first_ref text,
    r4_ev_at timestamptz, r4_ev_ref text, r4_ev_tsq text,
    pre2018_first_at timestamptz, future_first_at timestamptz, tied_first_at timestamptz,
    pr_id text, pr_created_at timestamptz, pr_status text,
    n_price_change integer NOT NULL DEFAULT 0,
    CONSTRAINT item_facts_pkey PRIMARY KEY (item_id)
);
CREATE INDEX IF NOT EXISTS item_facts_po_idx ON feat.item_facts (po_id);
CREATE INDEX IF NOT EXISTS item_facts_supplier_idx ON feat.item_facts (supplier_id);
CREATE TABLE IF NOT EXISTS feat.supplier_risk (
    as_of         timestamptz NOT NULL,
    supplier_id   text NOT NULL,
    run_id        text NOT NULL,
    version       text NOT NULL,
    score         numeric(5,2) NOT NULL,
    band          text NOT NULL,
    contributions jsonb NOT NULL,             -- {factor: "8.00"}; sums to score
    inputs        jsonb NOT NULL,             -- {factor: {"e":, "n":, "m":, "r":, "score":}}
    CONSTRAINT supplier_risk_pkey PRIMARY KEY (as_of, supplier_id),
    CONSTRAINT supplier_risk_score_check CHECK (score >= 0 AND score <= 100),
    CONSTRAINT supplier_risk_band_check CHECK (band IN ('GREEN', 'AMBER', 'RED'))
);
CREATE TABLE IF NOT EXISTS feat.conformance_violation (
    item_id  text NOT NULL, check_id text NOT NULL, as_of timestamptz NOT NULL, run_id text NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT conformance_violation_pkey PRIMARY KEY (item_id, check_id),
    CONSTRAINT conformance_violation_check_check CHECK (check_id IN ('D1','D2','D3','D4','D5','D6','D7'))
);
CREATE TABLE IF NOT EXISTS feat.lead_time_pred (
    item_id text NOT NULL, model_version text NOT NULL, as_of timestamptz NOT NULL, run_id text NOT NULL,
    p50_days numeric(8,2) NOT NULL, p90_days numeric(8,2) NOT NULL, promised_date date,
    predicted_late boolean,
    CONSTRAINT lead_time_pred_pkey PRIMARY KEY (item_id)
);
-- Catalog for every column of the tables above and of ops.exception_detail (L20).
CREATE TABLE IF NOT EXISTS feat.property (
    table_name       text NOT NULL,           -- 'feat.item_facts'
    column_name      text NOT NULL,
    datatype         text NOT NULL,
    provenance_class text NOT NULL,
    transform_ref    text NOT NULL,
    CONSTRAINT property_pkey PRIMARY KEY (table_name, column_name),
    CONSTRAINT property_class_check CHECK (provenance_class IN ('observed', 'derived', 'assigned_for_teaching', 'synthetic'))
);
-- INSERT ... ON CONFLICT DO UPDATE: one row per column of feat.build, feat.item_facts, feat.supplier_risk,
-- feat.conformance_violation, feat.lead_time_pred, ops.exception_detail; class 'derived' for every row;
-- transform_ref = the module that writes it ('ct_logic.features', 'ct_logic.risk', 'ct_logic.declare',
-- 'ct_logic.leadtime.model', 'ct_logic.exceptions').

-- 3. Exception evidence and history
CREATE TABLE IF NOT EXISTS ops.exception_detail (
    exception_id        text NOT NULL,
    rule_id             text NOT NULL,
    rule_version        text NOT NULL,
    subject_type        text NOT NULL,
    subject_key         text NOT NULL,
    item_id             text,
    po_id               text,
    supplier_id         text,
    reason              text NOT NULL,
    features            jsonb NOT NULL,
    feature_classes     jsonb NOT NULL,
    evidence            jsonb NOT NULL,
    features_sha256     text NOT NULL,
    relies_on_synthetic boolean NOT NULL,
    evidence_at         timestamptz,
    recommended_action  text,
    recommended_target  text,
    priority            numeric(20,4) NOT NULL DEFAULT 0,
    first_fired_as_of   timestamptz NOT NULL,
    last_fired_as_of    timestamptz NOT NULL,
    resolved_as_of      timestamptz,
    resolved_by         text,
    last_run_id         text NOT NULL,
    CONSTRAINT exception_detail_pkey PRIMARY KEY (exception_id),
    CONSTRAINT exception_detail_exception_fk FOREIGN KEY (exception_id) REFERENCES ont.exception (id),
    CONSTRAINT exception_detail_run_fk FOREIGN KEY (last_run_id) REFERENCES ops.logic_run (run_id),
    CONSTRAINT exception_detail_subject_check CHECK (subject_type IN ('invoice', 'po_item', 'purchase_order')),
    CONSTRAINT exception_detail_sha_check CHECK (features_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT exception_detail_resolved_by_check CHECK (resolved_by IS NULL OR resolved_by IN ('engine', 'user')),
    CONSTRAINT exception_detail_action_check CHECK (recommended_action IS NULL OR recommended_action IN
        ('HoldInvoice', 'OpenSupplierQuery', 'ApprovePurchaseOrder'))
);
CREATE INDEX IF NOT EXISTS exception_detail_po_idx ON ops.exception_detail (po_id);
CREATE INDEX IF NOT EXISTS exception_detail_item_idx ON ops.exception_detail (item_id);
CREATE INDEX IF NOT EXISTS exception_detail_supplier_idx ON ops.exception_detail (supplier_id);
CREATE INDEX IF NOT EXISTS exception_detail_rule_idx ON ops.exception_detail (rule_id);
CREATE TABLE IF NOT EXISTS ops.exception_event (       -- append-only
    exception_id      text NOT NULL,
    run_id            text NOT NULL,
    kind              text NOT NULL,
    as_of             timestamptz NOT NULL,
    status            text NOT NULL,
    severity          text NOT NULL,
    value_at_risk_eur numeric(18,2),
    features_sha256   text NOT NULL,
    CONSTRAINT exception_event_pkey PRIMARY KEY (exception_id, run_id),
    CONSTRAINT exception_event_kind_check CHECK (kind IN ('OPENED', 'UPDATED', 'RESOLVED', 'REOPENED')),
    CONSTRAINT exception_event_run_fk FOREIGN KEY (run_id) REFERENCES ops.logic_run (run_id)
);

-- 4. Inbox (DESIGN §6, §8): one row per PO with OPEN or ASSIGNED exceptions; refreshed each run.
CREATE MATERIALIZED VIEW IF NOT EXISTS ops.inbox_po AS
SELECT d.po_id,
       count(*)                                                            AS n_open,
       max(CASE e.severity WHEN 'HIGH' THEN 3 WHEN 'MEDIUM' THEN 2 ELSE 1 END) AS max_severity_rank,
       sum(coalesce(e.value_at_risk_eur, 0))                               AS value_at_risk_eur,
       sum(d.priority)                                                     AS group_priority,
       array_agg(DISTINCT e.rule_id ORDER BY e.rule_id)                    AS rules,
       min(d.evidence_at)                                                  AS oldest_evidence_at
FROM ont.exception e JOIN ops.exception_detail d ON d.exception_id = e.id
WHERE e.status IN ('OPEN', 'ASSIGNED') AND d.po_id IS NOT NULL
GROUP BY d.po_id
WITH NO DATA;
CREATE UNIQUE INDEX IF NOT EXISTS inbox_po_pkey ON ops.inbox_po (po_id);
CREATE INDEX IF NOT EXISTS inbox_po_rank_idx ON ops.inbox_po (group_priority DESC, po_id);
ALTER MATERIALIZED VIEW ops.inbox_po OWNER TO ct_logic;   -- REFRESH needs ownership

-- 5. Indexes on ont used by the features
CREATE INDEX IF NOT EXISTS invoice_supplier_posted_idx ON ont.invoice (supplier_id, posted_at);
CREATE INDEX IF NOT EXISTS process_event_activity_idx ON ont.process_event (activity);
CREATE INDEX IF NOT EXISTS event_object_item_idx ON ont.event_object (object_key) WHERE qualifier = 'item';

-- 6. Grants (no DEFAULT PRIVILEGES; a later table needs its own grant)
REVOKE ALL ON ops.clock, ops.logic_run, ops.exception_detail, ops.exception_event, feat.build,
    feat.item_facts, feat.supplier_risk, feat.conformance_violation, feat.lead_time_pred,
    feat.property FROM PUBLIC;
REVOKE ALL ON ops.inbox_po FROM PUBLIC;
GRANT USAGE ON SCHEMA ont, feat, ops TO ct_logic;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_logic;
GRANT INSERT, UPDATE ON ont.exception TO ct_logic;
GRANT UPDATE (risk_score, _ont_hash, _load_id, _loaded_at) ON ont.supplier TO ct_logic;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON feat.build, feat.item_facts, feat.conformance_violation,
    feat.lead_time_pred TO ct_logic;
GRANT SELECT, INSERT, UPDATE ON feat.supplier_risk TO ct_logic;
GRANT SELECT ON feat.property TO ct_logic;
GRANT SELECT, INSERT, UPDATE ON ops.clock, ops.logic_run, ops.exception_detail TO ct_logic;
GRANT SELECT, INSERT ON ops.exception_event TO ct_logic;
GRANT SELECT ON ops.load_run TO ct_logic;
```

Notes for the implementer: `ont.exception` columns are unchanged, so the pack and the bridge are
untouched. The 0006 `GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_bridge` already covers
`ont.exception`. `trainer` gets nothing here (0009 gives `ct_trainer` SELECT on `ont`, which the scorer
uses).

## 5. Package layout and interfaces

```
logic/
  pyproject.toml                 deps: ct-dataplane, ct-loader, psycopg[binary]>=3.2, zen-engine>=2.1,<2.2, lightgbm>=4.5,<5, pandas
  config/logic.json              L15–L17, L26, L27 knobs (task 4.3)
  config/activities.json         §3.1 roles (task 4.3)
  features/*.sql                 item_facts.sql, fingerprint.sql, r1_match.sql, r1_docs.sql, r2_paid_before_gr.sql,
                                 r3_dup_pairs.sql, r4_po_after_invoice.sql, r5_approval.sql, r6_price_change.sql,
                                 r7_requisition.sql, r8_late_payment.sql, dq1_quality.sql, declare_checks.sql,
                                 risk_inputs.sql, leadtime_dataset.sql, open_invoice_targets.sql
  rules/r1.json … r8.json, dq1.json, manifest.json
  rules/tests/<rule>.cases.json  Zen fixtures (input, expected) run in CI
  src/ct_logic/
    types.py canon.py            shared types and canonical JSON (task 4.1; code given below)
    config.py db.py clock.py runlog.py paths.py
    engine.py reference.py
    features.py exceptions.py priority.py risk_score.py risk.py declare.py
    specs/__init__.py specs/r1.py … specs/r8.py specs/dq1.py
    run.py replay.py export.py report.py
    leadtime/__init__.py leadtime/dataset.py leadtime/model.py leadtime/cli.py
  tests/ …                       unit tests (no database)
logic/conformance/src/ct_conformance/lab.py, nets.py   (pm4py only here)
tests/smoke/logic/               live tests on the scratch fixture database (conftest owned by 4.7)
tests/gate4/                     Gate 4 suite
trainer/ct_trainer/score.py      Gate 4 scorer (trainer repo, task 4.19)
```

`logic/src/ct_logic/paths.py`: `LOGIC_ROOT: Final = Path(__file__).resolve().parents[2]`;
`FEATURES_DIR = LOGIC_ROOT / "features"`, `RULES_DIR = LOGIC_ROOT / "rules"`, `CONFIG_DIR = LOGIC_ROOT /
"config"`; `def read_sql(name: str) -> str` (refuses names not matching `^[a-z0-9_]+\.sql$`). The
workspace installs `ct_logic` editable, so the paths resolve.

### 5.1 `types.py` and `canon.py` (task 4.1; exact)

```python
# types.py
RuleId = Literal["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1"]
RULE_IDS: Final[tuple[RuleId, ...]] = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1")
Severity = Literal["LOW", "MEDIUM", "HIGH"]
SubjectType = Literal["invoice", "po_item", "purchase_order"]
InputValue = bool | int | str
END_OF_TIME: Final = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
SEVERITY_RANK: Final[Mapping[str, int]] = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


@dataclass(frozen=True)
class Decision:
    fire: bool
    severity: Literal["NONE", "LOW", "MEDIUM", "HIGH"]
    reason: str


@dataclass(frozen=True)
class RunContext:
    run_id: str
    as_of: datetime
    reference_time: datetime  # least(as_of, data_end)
    tolerance_cents: int
    dup_amount_rel: Decimal
    dup_window_days: int
    dup_trigram_min: Decimal
    split_window_days: int
    resolve_entities: bool
    activities: Mapping[str, tuple[str, ...]]  # role -> names (bpi and sim merged, sorted)


@dataclass(frozen=True)
class Candidate:
    rule_id: RuleId
    subject_type: SubjectType
    subject_key: str
    item_id: str | None
    po_id: str | None
    supplier_id: str | None
    inputs: Mapping[str, InputValue]  # the engine input; money in cents
    features: Mapping[str, object]  # snapshot; canonical() must accept it
    feature_sources: Mapping[str, tuple[str, str]]  # feature -> (ont table, column)
    evidence: Mapping[str, object]
    evidence_at: datetime | None
    value_at_risk_eur: Decimal | None
    recommended_action: str | None
    recommended_target: str | None
    rank: tuple[str, ...] = ()  # tie-break among candidates of one subject


@dataclass(frozen=True)
class Fired:
    candidate: Candidate
    decision: Decision
    rule_version: str


class RuleSpec(Protocol):
    rule_id: RuleId
    subject_type: SubjectType
    sql_file: str

    def params(self, ctx: RunContext) -> dict[str, object]: ...
    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate: ...


# canon.py
def cents(value: Decimal) -> int: ...  # half-up to whole cents; refuses float (TypeError)
def money(value: Decimal | None) -> str | None: ...  # "1234.50"
def iso(ts: datetime | None) -> str | None: ...  # UTC "2018-03-05T10:00:00Z"; naive -> ValueError
def canonical(obj: object) -> str:
    ...
    # json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False); Decimal -> money(),
    # datetime -> iso(), date -> isoformat, tuple -> list; float -> TypeError


def sha256_text(text: str) -> str: ...
```

### 5.2 Other module signatures

```python
# config.py
@dataclass(frozen=True)
class LogicConfig:
    version: int; resolve_entities: bool; severity_weight: Mapping[str, Decimal]; rule_weight: Mapping[str, Decimal]
    decay_half_life_days: int; analysts: int; inbox_target_per_analyst: int
    risk: RiskConfig; leadtime: LeadtimeConfig; sha256: str          # of the file bytes
def load(path: Path = CONFIG_DIR / "logic.json", activities: Path = CONFIG_DIR / "activities.json") -> tuple[LogicConfig, Mapping[str, tuple[str, ...]]]
class ConfigError(ValueError): ...    # risk weights must sum to exactly 100; unknown keys refused
# db.py
def connect_logic(values: Mapping[str, str] | None = None) -> psycopg.Connection[tuple[object, ...]]
    # ct_loader.db pattern: connect_app, SET ROLE ct_logic, SET TIME ZONE 'UTC', autocommit off
def new_run_id(now: datetime, taken: Callable[[str], bool]) -> str   # logic-YYYYmmddTHHMMSSZ[-n]
# clock.py
def parse_as_of(text: str, cutover: datetime) -> datetime   # ISO with Z, 'cutover', 'end'; else ValueError
def parse_step(text: str) -> timedelta                       # '7d', '12h', '30d'; else ValueError
def get(conn) -> ClockState; def set_(conn, as_of, *, mode, run_id) -> ClockState; def advance(conn, step) -> ClockState
def main(argv) -> int        # show | set <as_of> | advance <step> | freeze | step <step>
# runlog.py
def start(conn, *, run_id, as_of, engine, rules, settings, fingerprint, started_at) -> None
def finish(conn, *, run_id, status, counts, export_sha256, finished_at) -> None
# engine.py
class Engine(Protocol):
    name: str
    def decide(self, rule_id: RuleId, inputs: Mapping[str, InputValue]) -> Decision: ...
class ZenEngine:                       # one zen.ZenEngine(); one decision per rule, created once
    def __init__(self, rules_dir: Path = RULES_DIR) -> None: ...
    def decide(self, rule_id, inputs) -> Decision: ...   # lru_cache on (rule_id, sorted input items)
def load_manifest(rules_dir: Path = RULES_DIR) -> dict[RuleId, str]   # rule -> "R1-1+ab12cd34"; sha mismatch -> ValueError
def make_engine(name: Literal["zen", "reference"]) -> Engine
# reference.py
class ReferenceEngine:  name = "reference"; def decide(self, rule_id, inputs) -> Decision: ...   # §3 tables in Python
# features.py
def fingerprint(conn) -> str
def ensure_item_facts(conn, activities, *, force: bool = False) -> tuple[bool, datetime]   # (rebuilt, data_end)
def stream(conn, sql_file: str, params: Mapping[str, object], itersize: int = 20_000) -> Iterator[dict[str, object]]
def classes(conn) -> Mapping[tuple[str, str], str]           # ont.property (object_type, name) -> class
# exceptions.py
@dataclass(frozen=True)
class ExcCounts: fired: int; opened: int; updated: int; resolved: int; reopened: int; unchanged: int
def select_winners(fired: Iterable[Fired]) -> list[Fired]   # one per (rule, subject): max severity, then min rank
def apply(conn, winners: Sequence[Fired], *, rules_in_scope: Sequence[RuleId], ctx: RunContext,
          classes: Mapping[tuple[str, str], str], loaded_at: datetime) -> dict[RuleId, ExcCounts]
# priority.py
def priority(value: Decimal | None, severity: str, rule_id: str, evidence_at: datetime | None,
             reference_time: datetime, cfg: LogicConfig) -> Decimal
def update(conn, ctx: RunContext, cfg: LogicConfig) -> int     # rows changed; then REFRESH MATERIALIZED VIEW ops.inbox_po
# risk_score.py (pure)
def smoothed_rate(e: int, n: int, m: Decimal, k: int) -> Decimal
def rate_factor(r: Decimal, m: Decimal) -> Decimal
def lead_factor(ratio: Decimal | None, n: int, k: int) -> Decimal
def score(inputs: Mapping[str, Decimal], weights: Mapping[str, int]) -> tuple[Decimal, dict[str, Decimal]]
def band(score: Decimal, bands: Mapping[str, int]) -> Literal["GREEN", "AMBER", "RED"]
# risk.py
def run(conn, ctx: RunContext, cfg: LogicConfig, *, loaded_at: datetime) -> dict[str, int]
    # snapshots upserted (unchanged rows not rewritten), ont.supplier rows changed
# declare.py
def run(conn, ctx: RunContext) -> dict[str, int]     # violations per check
# run.py
def run(conn, *, as_of: datetime, engine: Engine, rules: Sequence[RuleId] = RULE_IDS, risk: bool = True,
        declare: bool = True, export_path: Path | None = None, now: Callable[[], datetime]) -> RunResult
def main(argv) -> int   # --as-of ISO|cutover|end|clock (default clock) --engine zen|reference --rules R1,R3
                        # --no-risk --no-declare --export PATH|auto --resolve-entities true|false
# replay.py
def main(argv) -> int   # --from ISO --to ISO|end --step 30d [--engine]: sets the clock and runs each tick
# export.py
EXPORT_FIELDS: Final = ("id", "rule_id", "rule_version", "status", "severity", "subject_type", "subject_key",
    "item_id", "po_id", "supplier_id", "value_at_risk_eur", "reason", "features_sha256", "evidence_at",
    "priority", "recommended_action", "recommended_target")
def export(conn, path: Path) -> str      # every ont.exception row joined to its detail, sorted by id; returns sha256
# report.py
def main(argv) -> int    # fires per 1,000 items per rule and source, open PO groups per analyst,
                         # conformance counts, relies_on_synthetic share; writes data/work/logic/report-<as_of>.json
```

Exit codes for every CLI: 0 ok, 1 failure, 2 usage, 4 another logic run holds the advisory lock
(`pg_try_advisory_lock(hashtext('ct_logic'))`).

## 6. Run sequence and the exception writer

### 6.1 `run.run` (one call = one tick)

1. `pg_try_advisory_lock` (else exit 4). `run_id = new_run_id(now())`; `runlog.start` (status running).
2. `features.ensure_item_facts` (rebuild in one transaction: `TRUNCATE feat.item_facts`, `INSERT … SELECT`
   from `item_facts.sql`, upsert `feat.build`). `ctx = RunContext(…, reference_time = least(as_of, data_end))`.
3. For each spec of `specs.REGISTRY` in `RULE_IDS` order (filtered by `--rules`): `features.stream(spec.sql_file,
   spec.params(ctx))` → `spec.to_candidate` → `engine.decide(rule_id, candidate.inputs)` → keep `Fired` when
   `decision.fire`. Then `exceptions.select_winners`.
4. `exceptions.apply` (one transaction). 5. `priority.update` + `REFRESH MATERIALIZED VIEW ops.inbox_po`.
6. `risk.run` (unless `--no-risk`). 7. `declare.run` (unless `--no-declare`).
8. If `--as-of clock` or the clock row is absent: `clock.set_(as_of, mode=FROZEN, run_id)`.
9. `export.export` (when asked; `auto` = `data/work/logic/exceptions-<YYYYmmddTHHMMSSZ of as_of>.jsonl`;
   `end` → `exceptions-end.jsonl`). 10. `runlog.finish(status ok, counts)`: counts =
   `{rule: {fired, opened, updated, resolved, reopened, unchanged}, "risk": {...}, "declare": {...},
   "item_facts_rebuilt": bool}`. Prints one line per rule, the export SHA-256 and `run_id`. Any error →
   rollback of the open transaction, `runlog.finish(status failed)`, exit 1.

### 6.2 `exceptions.apply`

1. Load the existing rows of the rules in scope: `ont.exception` (all columns) `LEFT JOIN
   ops.exception_detail` (`resolved_by`, `features_sha256`, `first_fired_as_of`).
2. For each winner build the desired `ont.exception` row: `id = make_key("exc", rule.lower(),
   subject_key)`, `_src_system 'ct'`, `_src_record_id f"{rule}.{subject_key}"`, `org_id = ORG_ID`,
   `rule_id`, `rule_version`, `severity`, `subject_key`, `value_at_risk_eur`, the one subject column
   set, `status` by the table below, `_ont_hash = ct_loader.upsert.hash_row("Exception", row)`.
3. Transitions (rule in scope; "fires" = a winner exists for the id):

| Current status (resolved_by) | Fires | New status | Event |
| --- | --- | --- | --- |
| no row | yes | OPEN | OPENED |
| OPEN / ASSIGNED / SNOOZED | yes | unchanged | UPDATED if `severity`, `value_at_risk_eur`, `rule_version` or `features_sha256` changed, else none |
| DISMISSED, or RESOLVED (user) | yes | unchanged | UPDATED if changed |
| RESOLVED (engine) or RESOLVED with no detail row | yes | OPEN | REOPENED |
| OPEN / ASSIGNED / SNOOZED | no | RESOLVED, `resolved_by 'engine'`, `resolved_as_of = as_of` | RESOLVED |
| DISMISSED / RESOLVED | no | unchanged | none |
| OPEN with no detail row (the loader's DQ1) | yes | OPEN | UPDATED (adoption) |

4. Write: changed and new rows through `ct_loader.upsert.temp_like` + `copy_rows` + one `INSERT … ON
   CONFLICT (id) DO UPDATE … WHERE (o._ont_hash) IS DISTINCT FROM (EXCLUDED._ont_hash)`; `_load_id =
   run_id`, `_loaded_at = loaded_at` only on rows that change (an unchanged row keeps its load id).
   `ops.exception_detail` upsert for every fired id (`last_fired_as_of = as_of`, `last_run_id`,
   `first_fired_as_of` kept, `resolved_*` cleared on OPEN/REOPENED) and for resolved ids
   (`resolved_as_of`, `resolved_by`). One `ops.exception_event` row per event.
5. `features` stored = `canonical(candidate.features)`; `feature_classes` = `{feature: classes[source]}`
   (a missing catalog row is an error naming the column); `relies_on_synthetic`; `features_sha256 =
   sha256(canonical(features))`.

### 6.3 Determinism rules (every task)

No wall clock in anything hashed or exported (only `_loaded_at`, `started_at`, `finished_at` see it);
every query ends with `ORDER BY` a key; money is `Decimal` (psycopg returns numeric as Decimal) and
`cents()` refuses floats; `similarity()` is rounded to 4 dp in SQL; LightGBM single-threaded with
`deterministic=True`; dict iteration only over sorted keys when the order reaches output.

## 7. Tasks and waves

Model routing (CLAUDE.md): Opus wrote this spec and reviews; Haiku 5.5 high writes the failing tests,
then the code; Sonnet does dependencies, Makefile and wiring. Inside a wave no two tasks write the same
file. "Live" tests run against the **scratch database** of task 4.7 (`PG_DB=ct_logic_scratch`), never the
dev database holding BPI, except the Gate 4 suite.

| Wave | Task | Model | Owns (only these files) | Depends on |
| --- | --- | --- | --- | --- |
| 0 | 4.1 dependencies + shared types | Sonnet (deps), Haiku (types) | `logic/pyproject.toml`, `logic/conformance/pyproject.toml`, root `pyproject.toml` (`[[tool.mypy.overrides]]` for `zen`, `lightgbm`, `pm4py`: `ignore_missing_imports = true`), `uv.lock`, `logic/src/ct_logic/types.py`, `canon.py`, `paths.py`, `logic/tests/test_canon.py` | L12 |
| 0 | 4.0 measurements | Opus (Haiku scripts) | `docs/phases/PHASE_4_MEASUREMENTS.md`, `logic/scripts/measure.py` | Gate 3 data for the full numbers; 4.1 for the Zen probe |
| A ‖ | 4.2 migration | Haiku | `infra/postgres/migrations/0011_logic.sql` | 4.1 |
| A ‖ | 4.3 core | Haiku | `ct_logic/config.py`, `db.py`, `clock.py`, `runlog.py`, `logic/config/logic.json`, `logic/config/activities.json` | 4.1 |
| A ‖ | 4.4 Zen tables + engine | Haiku | `logic/rules/*.json`, `logic/rules/manifest.json`, `logic/rules/tests/*.cases.json`, `ct_logic/engine.py` | 4.1 |
| A ‖ | 4.5 reference twin | Haiku | `ct_logic/reference.py` | 4.1 |
| A ‖ | 4.6 priority + risk maths | Haiku | `ct_logic/priority.py` (pure `priority()` only; `update()` stub raising NotImplementedError), `ct_logic/risk_score.py` | 4.1 |
| A ‖ | 4.7 scratch database + fixture | Sonnet (script), Haiku (fixture) | `infra/scripts/scratch_logic_db.sh`, `logic/tests/fixtures/ont_logic.sql`, `logic/tests/fixtures/EXPECTED.md`, `tests/smoke/logic/__init__.py`, `tests/smoke/logic/conftest.py` | 4.1 (0011 applied by the script once 4.2 lands) |
| B ‖ | 4.8 item facts | Haiku | `ct_logic/features.py`, `logic/features/item_facts.sql`, `fingerprint.sql` | A |
| B ‖ | 4.9 exception writer | Haiku | `ct_logic/exceptions.py` | A |
| B ‖ | 4.10 declare checks | Haiku | `ct_logic/declare.py`, `logic/features/declare_checks.sql` | A |
| B ‖ | 4.11 lead-time dataset | Haiku | `ct_logic/leadtime/__init__.py`, `leadtime/dataset.py`, `logic/features/leadtime_dataset.sql` | A |
| B ‖ | 4.19 Gate 4 scorer | Haiku (Opus reviews separation) | `trainer/ct_trainer/score.py`, `trainer/tests/test_score.py` (trainer repo) | export format (§5.2) only |
| C ‖ | 4.12 specs R1 R2 R4 R7 | Haiku | `ct_logic/specs/r1.py`, `r2.py`, `r4.py`, `r7.py`, `logic/features/r1_match.sql`, `r1_docs.sql`, `r2_paid_before_gr.sql`, `r4_po_after_invoice.sql`, `r7_requisition.sql`, `open_invoice_targets.sql` | 4.8 |
| C ‖ | 4.13 specs R3 R8 DQ1 | Haiku | `ct_logic/specs/r3.py`, `r8.py`, `dq1.py`, `logic/features/r3_dup_pairs.sql`, `r8_late_payment.sql`, `dq1_quality.sql` | 4.8 |
| C ‖ | 4.14 specs R5 R6 | Haiku | `ct_logic/specs/r5.py`, `r6.py`, `logic/features/r5_approval.sql`, `r6_price_change.sql` | 4.8 |
| C ‖ | 4.15 lead-time model | Haiku; Opus leakage review | `ct_logic/leadtime/model.py`, `leadtime/cli.py` | 4.11 |
| C ‖ | 4.16 pm4py lab | Haiku | `logic/conformance/src/ct_conformance/lab.py`, `nets.py` | 4.1 |
| C ‖ | 4.17 risk | Haiku | `ct_logic/risk.py`, `logic/features/risk_inputs.sql`, and `priority.update()` in `ct_logic/priority.py` (4.6 is done by then) | 4.6, 4.8, 4.9 |
| D | 4.18 orchestrator | Haiku | `ct_logic/specs/__init__.py` (REGISTRY), `run.py`, `replay.py`, `export.py`, `report.py` | C |
| D ‖ | 4.20 wiring | Sonnet | `Makefile`, `logic/README.md`, `logic/conformance/README.md`, `.gitignore` (`data/work/logic/`, `data/work/models/`, `data/work/conformance/`) | C |
| E | 4.21 Gate 4 suite | Haiku tests, Sonnet target | `tests/gate4/__init__.py`, `tests/gate4/conftest.py`, `tests/gate4/test_gate4_*.py` | D |
| E | 4.22 reviews | Opus | — (`code-reviewer` on all; `security-reviewer` on 0011 grants and the scorer's separation) | D |
| E | 4.23 docs | Opus (ADR), Sonnet | `docs/DECISIONS.md` (ADR-18), `docs/RUNBOOK.md` ("Logic"), `docs/API.md` (none: no endpoint; note only), `docs/ONTOLOGY_REQUIREMENTS.md` §4 statuses | 4.22 |
| E | 4.24 gate verification | Opus | evidence in RUNBOOK | all |

Each task's tests are its own files (`logic/tests/test_<module>.py`, `tests/smoke/logic/test_<module>_live.py`),
written first and red. Critical path: 4.1 → 4.2/4.7 → 4.8 → 4.12–4.14 → 4.18 → 4.21 → 4.24.
Can start before Gate 3: everything except 4.0's full-data numbers, the full-data parts of 4.15, 4.21
and 4.24.

### 7.1 Per-task specification and tests (tests first; expected values are exact)

**4.0 Measurements** (`logic/scripts/measure.py`, read-only, `ct_app` + `SET ROLE ct_bridge`). Record in
`PHASE_4_MEASUREMENTS.md`: (a) distinct `activity` per `_src_system` with counts; confirm every §3.1 name
exists and fix the sim `po_create` list; (b) distinct `material.item_type` (confirm `Service`); (c) BPI
items without a requisition, with a `Remove Payment Block` before the first GR, with `ts_quality <>
'OK'` events (expected natural volumes of R7, R2, DQ1); (d) `item_facts.sql` time and peak RSS on the
full data (scratch schema, dropped after); (e) `r3_dup_pairs.sql` time and pair count; (f) `zen`
probe: build the R8 table, evaluate `{"late_days": 1}` → `{"fire": true, "severity": "LOW", "reason":
"PAID_LATE"}`, time 100,000 evaluations. Stop and amend §3 if a name differs; stop rules in §10.

**4.1 Dependencies and shared types.** `uv add` in the members (L12); `uv lock`; `make lint` green.
`test_canon.py`: `cents(Decimal("1.005")) == 101`; `cents(Decimal("-1.005")) == -101`;
`cents(Decimal("0.004")) == 0`; `cents(1.0)` → `TypeError`; `money(Decimal("5")) == "5.00"`;
`iso(datetime(2018,3,5,10,tzinfo=UTC)) == "2018-03-05T10:00:00Z"`; naive datetime → `ValueError`;
`canonical({"b": 1, "a": Decimal("2.5")}) == '{"a":"2.50","b":1}'`; `canonical(1.5)` → `TypeError`;
`END_OF_TIME.isoformat() == "9999-12-31T23:59:59+00:00"`.

**4.2 Migration** (§4). `tests/smoke/test_logic_migration_live.py` (dev database, rolled back):
applies twice in one transaction; `ct_logic` flags (NOLOGIN, no superuser/createrole/bypassrls); the
`ct_app` membership `inherit_option = false`, `set_option = true`; after `SET ROLE ct_logic`:
`DELETE FROM ont.invoice WHERE false` → `InsufficientPrivilege`; `UPDATE ont.supplier SET name = name
WHERE false` → `InsufficientPrivilege`; `UPDATE ont.supplier SET risk_score = risk_score WHERE false`
→ ok; `UPDATE ops.exception_event SET kind = kind WHERE false` → `InsufficientPrivilege`; reading
`trainer.planted_value` → `InsufficientPrivilege` (skip when schema `trainer` is absent); every column of
the six tables (information_schema) has exactly one `feat.property` row, all `derived`;
`pg_matviews.matviewowner` of `ops.inbox_po` = `ct_logic`.

**4.3 Core.** `logic/config/logic.json`:

```json
{"version": 1, "resolve_entities": true,
 "severity_weight": {"HIGH": "3", "MEDIUM": "2", "LOW": "1"}, "rule_weight": {"DQ1": "0.1"},
 "decay_half_life_days": 30, "analysts": 5, "inbox_target_per_analyst": 200,
 "risk": {"version": "1", "prior_strength": 100, "lead_prior_strength": 10,
          "weights": {"lead_ratio": 10, "late_share": 15, "mismatch": 12, "duplicate": 12, "debit_memo": 6,
                      "price_change": 7, "cancellation": 6, "payment_block": 6, "after_the_fact": 6,
                      "lei_status": 6, "parent_foreign": 5, "repex": 5, "chain": 4},
          "bands": {"RED": 60, "AMBER": 30}},
 "leadtime": {"version": "1", "seed": 20261213, "horizon_days": 180, "train_from": "2018-01-01",
              "train_to": "2018-07-01", "test_from": "2018-09-01"}}
```

`activities.json`: `{"po_create": {"bpi": [...], "sim": [...]}, ...}` with the §3.1 roles. Tests
(`test_config.py`, `test_clock.py`, `test_db.py`): loads; weights ≠ 100 → `ConfigError`; an unknown key →
`ConfigError`; `sha256` equals the file's; roles merged and sorted; `parse_as_of("end") == END_OF_TIME`;
`parse_as_of("cutover", c) == c`; `"2018-11-01T00:00:00Z"` ok; `"2018-11-01"` and a naive time →
`ValueError`; `parse_step("7d") == timedelta(days=7)`, `"12h"` ok, `"0d"` and `"7w"` → `ValueError`;
`new_run_id(datetime(2026,12,13,9,5,7,tzinfo=UTC), taken=lambda s: False) == "logic-20261213T090507Z"`, and
with the base taken → `"logic-20261213T090507Z-1"`; `connect_logic` issues `SET ROLE ct_logic` and `SET
TIME ZONE 'UTC'` (fake connection). Live (`tests/smoke/logic/test_clock_live.py`): `set end`, `advance 7d`
from 2018-01-01 → 2018-01-08, `freeze` keeps `as_of`.

**4.4 Zen tables and engine.** One JDM file per rule with exactly this node shape:

```json
{"contentType": "application/vnd.gorules.decision",
 "nodes": [
  {"id": "in", "type": "inputNode", "name": "features", "position": {"x": 0, "y": 0}},
  {"id": "table", "type": "decisionTableNode", "name": "R8", "position": {"x": 300, "y": 0},
   "content": {"hitPolicy": "first",
     "inputs": [{"id": "late_days", "name": "late_days", "field": "late_days"}],
     "outputs": [{"id": "fire", "name": "fire", "field": "fire"},
                 {"id": "severity", "name": "severity", "field": "severity"},
                 {"id": "reason", "name": "reason", "field": "reason"}],
     "rules": [
      {"_id": "r1", "late_days": "<= 0", "fire": "false", "severity": "\"NONE\"", "reason": "\"ON_TIME\""},
      {"_id": "r2", "late_days": ">= 30", "fire": "true", "severity": "\"HIGH\"", "reason": "\"PAID_LATE\""},
      {"_id": "r3", "late_days": ">= 7", "fire": "true", "severity": "\"MEDIUM\"", "reason": "\"PAID_LATE\""},
      {"_id": "r4", "late_days": "", "fire": "true", "severity": "\"LOW\"", "reason": "\"PAID_LATE\""}]}},
  {"id": "out", "type": "outputNode", "name": "decision", "position": {"x": 600, "y": 0}}],
 "edges": [{"id": "e1", "sourceId": "in", "targetId": "table", "type": "edge"},
           {"id": "e2", "sourceId": "table", "targetId": "out", "type": "edge"}]}
```

Rows and inputs are those of §3.2–§3.10 in table order; input ids equal the field names. If 4.0's probe
shows a different JDM key spelling in zen 2.1, follow the probe and note it in MEASUREMENTS; the
row semantics do not change. Allowed input cells match `^$|^(true|false)$|^(<=|>=|<|>) -?[0-9]+$|^"[A-Z0-9_]+"(, "[A-Z0-9_]+")*$`.
`manifest.json`: `{"R1": {"file": "r1.json", "version": "1", "sha256": "…"}, …}`. Fixtures
`rules/tests/<rule>.cases.json`: `[{"name": …, "input": {…}, "expected": {"fire": …, "severity": …,
"reason": …}}]`; every row of the table is hit at least once, plus these boundaries (other inputs at
neutral values: three-way flow, counts 1, booleans false, kind `EVENT_TS`):

| Rule | Input → expected |
| --- | --- |
| R1 | `abs_gap 100, excess 0` → false WITHIN_TOLERANCE; `101, 1` → LOW GAP; `9999, 9899` → LOW; `10000` → MEDIUM; `99999` → MEDIUM; `100000` → HIGH; `TWO_WAY, 50000` → SKIPPED_FLOW; `n_gr 0, missing_goods_rule true` → HIGH MISSING_GOODS; `n_gr 0, false` → AWAITING_GR; `n_inv 0` → NO_INVOICE |
| R2 | `value 99999` → LOW; `100000` → MEDIUM; `1000000` → HIGH; `is_service true` → SERVICE_ITEM; `clear_before_gr false` → RECEIPT_FIRST; `CONSIGNMENT` → SKIPPED_FLOW; `clear_visible false` → NO_CLEARING |
| R3 | `SUPPLIER, exact, exact` → HIGH EXACT; `SUPPLIER, number_exact false` → MEDIUM FUZZY; `ENTITY, resolve false, exact, exact` → false ENTITY_NOT_RESOLVED; `ENTITY, resolve true, exact, exact` → HIGH |
| R4 | `days 0, before true` → LOW; `6` → LOW; `7` → MEDIUM; `29` → MEDIUM; `30` → HIGH; `evidence_ts_ok false` → ROUTED_TO_DQ1; `before false` → PO_FIRST; `c_visible false` → PO_NOT_YET |
| R5 | `over 1` → LOW; `over 0` → WITHIN_LIMIT; `99999` → LOW; `100000` → MEDIUM; `1000000` → HIGH; `missing` → NO_APPROVER; `system` → SYSTEM_APPROVER; `over 0, split` → MEDIUM SPLIT; `over 1, split` → LOW OVER_LIMIT |
| R6 | `max 100, excess 0` → WITHIN_TOLERANCE; `101, 1` → LOW; `10000` → MEDIUM; `100000` → HIGH; `-500, -600` → WITHIN_TOLERANCE |
| R7 | each `pr_state` → its row; `"FOO"` → false UNKNOWN_STATE; `c_visible false` → PO_NOT_YET |
| R8 | `-3` → ON_TIME; `0` → ON_TIME; `1` → LOW; `6` → LOW; `7` → MEDIUM; `29` → MEDIUM; `30` → HIGH |
| DQ1 | `REUSED_ID` → MEDIUM; `PRE_2018` → LOW TS_PRE_2018; `FUTURE` → LOW TS_FUTURE; `TIED` → LOW TS_TIED; `OK` → false OK |

`test_engine.py`: every file parses; manifest SHA matches (a byte change without a manifest update
fails with the rule named); the last row of every table has all input cells empty; every input cell
matches the grammar; every case passes through `ZenEngine`; `rule_version("R8")` = `"R8-1+" + sha[:8]`;
the same input twice returns the identical `Decision` (cache); an unknown rule → `KeyError`.

**4.5 Reference twin.** `ReferenceEngine.decide` implements the nine tables as ordered `if` chains,
first match wins, outputs identical. `test_reference.py` holds the same boundary list as 4.4 inline
(it does not read 4.4's files) and checks a missing input key → `KeyError` naming it.

**4.6 Priority and risk maths.** `test_priority.py` (cfg defaults; `ref = 2018-06-01T00:00Z`):
value 1000, HIGH, R1, evidence `ref − 30 d` → `Decimal("1500.0000")`; evidence = ref → `3000.0000`;
evidence after ref → `3000.0000`; evidence NULL → `3000.0000`; DQ1 LOW value 1000 at ref → `100.0000`;
value NULL → `0.0000`; MEDIUM value 100 at `ref − 60 d` → `50.0000`. `test_risk_score.py`:
`smoothed_rate(0, 0, Decimal("0.1"), 100) == Decimal("0.1")`; with `m = 0.01`, `k = 100`: `(1, 1)` →
`r = 2/101`, factor `0.490099…`, contribution with weight 12 = `5.88`; `(15, 500)` → `r = 16/600`,
factor `0.83333…`, contribution `10.00` (the 500-PO supplier outranks the 1-PO one, DESIGN §6);
`(0, 50)` → 0; `m = 0` → factor 0; `lead_factor(None, 0, 10) == 0`; `lead_factor(Decimal(2), 10, 10)
== Decimal("0.5")`; `lead_factor(Decimal(3), 0, 10) == 0`; `score` = Σ rounded contributions;
`band(59.99) == "AMBER"`, `band(60) == "RED"`, `band(29.99) == "GREEN"`, `band(30) == "AMBER"`.

**4.7 Scratch database and fixture.** `infra/scripts/scratch_logic_db.sh create|drop`: owner login
from the environment (never printed); refuses any database name other than `ct_logic_scratch_tpl` /
`ct_logic_scratch`; creates `ct_logic_scratch_tpl`, applies `infra/postgres/init/001_schemas.sql` and
every migration in order (needs 0008–0011), loads `logic/tests/fixtures/ont_logic.sql` in one
transaction, grants `CONNECT` to `ct_app`. `tests/smoke/logic/conftest.py`: skip unless
`CT_LOGIC_SCRATCH=1`; module fixture creates `ct_logic_scratch` `TEMPLATE ct_logic_scratch_tpl` and drops
it after; `logic_conn` (`ct_app` → `SET ROLE ct_logic`), `owner_conn`. The fixture content is §8;
`EXPECTED.md` repeats §8.2 as the single list the live tests import (parsed table).

**4.8 Item facts.** `item_facts.sql` implements §3.1 with role arrays as parameters
(`%(act_po_create)s::text[]`, …). `fingerprint.sql` returns per table `(count, sum of
('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint)` for every `ont` object table, the same over
`md5(coalesce(price_before_eur::text, '') || '|' || coalesce(price_after_eur::text, ''))` for
`process_event`, and over `md5(event_id || '|' || object_key || '|' || qualifier)` for `event_object`;
`fingerprint()` = SHA-256 of `canonical()` of that mapping. Live tests: built rows = fixture items (count
in EXPECTED.md); `FX-R2-A` `clear_first_at = 2018-04-05T10:00:00Z`; `FX-R4-A` `r4_ev_at =
2018-06-01T10:00:00Z`, `r4_ev_tsq = 'OK'`; `FX-R4-C` `r4_ev_tsq = 'PRE_2018'`; `FX-R1-F`
`inv_first_at` from the non-cancelled invoice only; second `ensure_item_facts` → `rebuilt = false`; an
owner `UPDATE` of one `_ont_hash` → `rebuilt = true`; `data_end` = max OK event time of the fixture.

**4.9 Exception writer.** Unit (`test_exceptions.py`, no DB): `select_winners` keeps HIGH over MEDIUM,
then the smaller `rank`; the transition table of §6.2 as a pure function `transition(current_status,
resolved_by, has_detail, fires, changed) -> (status, event | None)` with one test per row. Live
(`test_exceptions_live.py`, fake `Fired` objects on fixture subjects): first apply → OPENED rows with
`_src_system 'ct'`, `_src_record_id 'R1.<key>'`, `_ont_hash == hash_row("Exception", row)`; second
identical apply → all counts 0 except `unchanged`; drop one → RESOLVED with `resolved_by 'engine'`;
re-add → REOPENED; owner sets one row DISMISSED → re-apply leaves it DISMISSED; the fixture's loader
DQ1 row is adopted (status OPEN, new `rule_version`, event UPDATED); `ops.exception_event` has one row
per transition; `feature_classes` of an R5 candidate contain `approval_limit_eur: synthetic` and
`relies_on_synthetic = true`; a feature source with no catalog row → `ValueError` naming it.

**4.10 Declare checks.** Live on the fixture at `end`: exactly the violations of §8.3; a second run
leaves the same rows; rows of a previous run are replaced, not added.

**4.11 Lead-time dataset.** Unit: the history builder with items A (c 01-01, GR 01-10), B (c 01-05, GR
01-20), C (c 01-15), same supplier → C's `sup_n_prior = 1` (only A's GR is before 01-15),
`sup_median_prior = 9.0`; B's `sup_n_prior = 0` (A's GR 01-10 is after B's c 01-05); exclusion reasons
counted (`censored`, `gr_before_po`, `bad_ts`, `no_follow_up`) on a 6-item list with one of each;
`value_band` edges (99.99 → 0, 100 → 1, 100000 → 4). Live: dataset rows on the fixture sorted by item id;
two calls → equal SHA-256 of the canonical rows.

**4.12–4.14 Rule specs.** Each spec module defines `SPEC: RuleSpec` with `to_candidate` building the
inputs of §3 (money through `cents()` only) and `feature_sources`. Unit tests per spec feed hand-made
rows (dicts as the SQL returns them) and check inputs, value, evidence_at, recommended action. Live
tests per spec (`tests/smoke/logic/test_spec_<rule>_live.py`): stream the SQL on the fixture at the
clocks of §8.2, decide with `ReferenceEngine`; at `end` the fired (subject, severity, reason,
value_at_risk) set for that rule equals §8.2 **exactly** (no extra fires); at the other clocks only the
listed items are asserted. R3 also with
`resolve_entities=false`.

**4.15 Lead-time model.** `train(dataset, cfg) -> Report` and `predict(conn, ctx)`. Tests: on a seeded
synthetic dataset of 3,000 rows (lead = 5 + 3·value_band + noise from `random.Random(7)`), the model
beats the baseline (`shipped = true`), coverage of P90 in [0.8, 0.97]; two trainings give byte-equal
model files; a dataset where the target is constant → `shipped = false` (cannot beat an exact
baseline); split dates follow §3.13 (embargo from the train P90). Opus reviews leakage: no feature
reads a row with time ≥ `c_at` (test: adding a future-completed item does not change any earlier
row's features).

**4.16 pm4py lab.** `nets.py` builds four reference Petri nets (one per flow) from activity sequences:
THREE_WAY_INV_AFTER_GR `po_create → GR → invoice → clear`; THREE_WAY_INV_BEFORE_GR `po_create → invoice
→ GR → clear`; TWO_WAY `po_create → invoice → clear`; CONSIGNMENT `po_create → GR`. `lab.py --flow F
--variants N --time-limit 10`: top-N variants by frequency (ties by variant string), token replay fitness
per variant, alignments per variant with the time limit, writes `data/work/conformance/<flow>.json`.
Tests: a 5-trace hand log where 4 traces fit → fitness 1.0 for those, < 1 for the deviant; output JSON
sorted; pm4py imported only inside `ct_conformance` (static test in 4.21).

**4.17 Risk and priority update.** `risk_inputs.sql` per §3.12; `risk.run` upserts `feat.supplier_risk`
for `as_of` (unchanged rows not rewritten) and updates `ont.supplier.risk_score` + `_ont_hash`
(`hash_row("Supplier", row)`) only where the score changed; `priority.update` recomputes priority for
OPEN/ASSIGNED/SNOOZED exceptions, writes changed rows, refreshes `ops.inbox_po`. Live: S4 (LAPSED) has
`contributions.lei_status = "6.00"`; every snapshot's contributions sum to its score; second run → 0
supplier rows changed; inbox has one row per PO with an OPEN exception at `end`, `group_priority` = Σ
member priorities.

**4.18 Orchestrator.** Registry in `RULE_IDS` order. `test_engine_parity.py` (unit): every
`cases.json` input plus 500 inputs per rule from `random.Random(20261213)` over each input's domain →
`ZenEngine` and `ReferenceEngine` agree. Live (`test_run_live.py`): end-of-data run on the fixture gives
exactly §8.2; second run → every rule `opened = updated = resolved = reopened = 0`, equal export
SHA-256; `--engine reference` → same export SHA-256; the clock checks of §8.2; path check: runs at
2018-02-15 → 2018-04-06 → end versus a direct `end` on a fresh template → equal export lines after
removing rows with status RESOLVED; `FX-LC-A` R1 is RESOLVED (engine) after the path and REOPENED
when the clock goes back to 2018-02-15; `export` lines are sorted and contain only `EXPORT_FIELDS`.

**4.19 Gate 4 scorer** (trainer repo, §9.2). `score.py --export PATH --key answer_key.json
[--show]`; connects as `ct_trainer_login` (`SET ROLE ct_trainer`) to map target keys to items and POs.
Prints only `R1 3/3 … DQ 3/3 X 3/3 planted 30/30 controls_fp 0/20`; `--show` adds case ids (never keys
or values); writes `trainer/runs/gate4-<as_of>-<sha8>.json` and appends misses to `trainer/MISS_LOG.md`
(DESIGN §10 columns). Tests with a 4-case toy key and export: hit, miss, control false positive, the
`requires_entity_resolution` case reported as entity-resolution miss; stdout contains no key.

**4.20 Wiring.** Make targets: `logic` (`python -m ct_logic.run --as-of clock --export auto`),
`logic-clock CMD=…`, `logic-replay FROM= TO= STEP=`, `logic-report`, `leadtime`, `conformance-lab
FLOW=`, `logic-scratch` (4.7 script), `gate4` (§9.1 sequence). READMEs: commands, the clock, the engine
twin, the AGPL note.

**4.21 Gate 4 suite** (§9.1). **4.22 Reviews:** `code-reviewer` on all modules (determinism and
leakage first); `security-reviewer` on 0011 grants, `exceptions.py` (no ERPNext path), and the scorer's
separation. **4.23 Docs:** ADR-18 = L1–L33 + measured numbers + the miss log summary (counts only);
RUNBOOK "Logic" (commands, times, RAM); ONTOLOGY_REQUIREMENTS §4: R1 tolerance decided (O1), R1/R7/R8
logic done; §7 open item closed.

## 8. Scratch fixture and expected values (task 4.7 writes it; 4.8–4.18 assert it)

Hand-written rows; nothing comes from the planter or the answer key. `_ont_hash = md5(id) || md5(id)`,
`_load_id 'fixture-logic'`, `_loaded_at 2026-12-13T00:00:00Z`, `org_id 'org.ct.main'`. All times UTC.

### 8.1 Masters and defaults

- **Suppliers:** `sup.bpi.S1` (LE `le.syn.A`, ISSUED, NL), `sup.bpi.S2` and `sup.bpi.S3` (both LE `le.syn.B`,
  ISSUED, DE), `sup.bpi.S4` (LE `le.syn.C`, **LAPSED**, GB), `sup.sim.SIM1` (no LE). Valid synthetic LEIs
  per the 0006 check (any 18 alphanumerics + 2 digits).
- **Employees:** `emp.bpi.BUY` (limit 10000.00), `emp.bpi.LEAD` (50000.00), `emp.bpi.CRE` (10000.00),
  `emp.bpi.batch_fx` (`is_system_actor`, NULL limit), `emp.sim.U1` (NULL limit).
- **Materials:** `mat.bpi.STD` (`item_type 'Standard'`), `mat.bpi.SVC` (`'Service'`).
- **Per BPI item `poi.bpi.<X>` (defaults unless the row says otherwise):** own PO `po.bpi.<X>`
  (`document_no` X, company `companyID_0000`, status APPROVED, `grand_total_eur = net`, supplier S1,
  `created_by CRE`, `approved_by LEAD`, `order_date` = c's date); flow `THREE_WAY_INV_AFTER_GR`; material
  STD; `quantity 1`, `unit_price = net`; event `Create Purchase Order Item` at **c** (10:00 on the given
  date; **default c = 2018-02-01T10:00:00Z**); requisition `pr.bpi.<X>` (status CREATED, `created_at = c − 1 day`) with its `Create Purchase
  Requisition Item` event at the same time; no other documents. Each document has its event at the
  document's time (GR → `Record Goods Receipt`, invoice → `Record Invoice Receipt`, payment → `Clear
  Invoice`) and `event_object` rows (`item`, `order`, `supplier`, plus the document itself, plus
  `invoice` on a payment event). Invoices: number `D<6-digit ordinal>` (unique), SUBMITTED with
  `outstanding = amount`, `due_date = posted date + 30 d`; a paid invoice is PAID with outstanding 0.
  Every fixture invoice amount of one supplier differs from every other by > 1% unless the row is an R3
  case. Events of one item never share a timestamp unless the row says so.
- **Sim items `poi.sim.<X>`:** PO `po.sim.<X>` (company `sim`, supplier SIM1, APPROVED by `emp.sim.U1`,
  total = net), event with the first sim `po_create` name at c, requisition `pr.sim.<X>` APPROVED at c −
  1 day with `purchase_order_id = po.sim.<X>`, `po_item_id` NULL.

### 8.2 Items and the expected exception set

"End" = run at `end`, `resolve_entities = true`. Anything not listed must **not** fire.

| Item / PO | Setup beyond defaults (dates 2018) | Expected at end | Other clock checks |
| --- | --- | --- | --- |
| R1-A | net 1000.00; GR 03-05 value 1000.00; invoice 03-06 1001.00 | — | |
| R1-B | net 1100.00; GR 03-05 1100.00; invoice 03-06 1101.01 | R1 LOW GAP 1.01 | |
| R1-C | net 1300.00; GR 03-05 1300.00; invoice 03-06 1500.00 | R1 MEDIUM GAP 200.00, action HoldInvoice on that invoice | |
| R1-D | TWO_WAY; net 1700.00; invoice 03-06 1800.00 | — | |
| R1-E | THREE_WAY_INV_BEFORE_GR; net 2000.00; invoice 03-01; GR 03-20 2000.00 | — | 03-10: — (AWAITING_GR) |
| R1-F | net 2300.00; GR 03-05 2300.00; invoice 03-06 2300.00 CANCELLED; invoice 03-08 2300.00 | — | |
| sim SIM-G | net 100.00; GR (value NULL) 03-05; invoice 03-06 101.50 | R1 LOW GAP 1.50 | |
| sim SIM-H | net 130.00; invoice 03-06 130.00; no GR | R1 HIGH MISSING_GOODS 130.00 | |
| R2-A | INV_BEFORE_GR; net 3000.00; invoice 04-01; payment 04-05 (Clear Invoice); GR 04-10 3000.00 | R2 MEDIUM 3000.00 | 04-04: —; 04-06: R2 MEDIUM |
| R2-B | as R2-A, net 3300.00, payment and GR both at 04-10T10:00 | DQ1 LOW TS_TIED (no R2) | |
| R2-C | as R2-A, net 3500.00, material SVC | — | |
| R2-D | INV_BEFORE_GR; net 3700.00; invoice 04-01; `Remove Payment Block` event 04-03; GR 04-10; payment 04-15 | R2 MEDIUM 3700.00 | |
| R2-E | TWO_WAY; net 4000.00; invoice 04-01; payment 04-05 | — | |
| R3-A1 / R3-A2 | TWO_WAY each; invoices `INV-001234` 5000.00 at 05-01 / 05-06 | R3 HIGH EXACT on A2's invoice, 5000.00 | |
| R3-B1 / R3-B2 | `INV-002000` 5600.00 05-01 / `INV-002000 ` (trailing space) 5600.00 05-13 | R3 HIGH on B2's invoice | |
| R3-C1 / R3-C2 | `F0004567` 6200.00 05-01 / `4567` 6218.60 05-21 | R3 MEDIUM FUZZY on C2's invoice, 6218.60 | |
| R3-D1 / R3-D2 | `INV-003000` 6900.00 / 7245.00 (5%), 05-01 / 05-04 | — | |
| R3-E1 / R3-E2 | `INV-004000` 7600.00 05-01 / 06-15 (45 d) | — | |
| R3-F1 / R3-F2 | supplier S2 / S3 (same LE B); `X-777` 8400.00 05-01 / 05-04 | R3 HIGH on F2's invoice (basis ENTITY) | `resolve_entities=false`: — |
| R3-G1 / R3-G2 | supplier S1 / S4 (different LEs); `Y-888` 9300.00 05-01 / 05-02 | — | |
| R4-A | net 10500.00; `Vendor creates invoice` 06-01T10:00; c 06-13 | R4 MEDIUM (12 days) 10500.00 | 06-05: — |
| R4-B | TWO_WAY; net 9800.00; invoice 06-12T08:00 9800.00; c 06-13 | R4 LOW (1 day) | |
| R4-C | net 10200.00; `Vendor creates invoice` at 1948-01-26T00:00:00Z (`PRE_2018`); c 06-13 | DQ1 LOW TS_PRE_2018 (no R4) | |
| R4-D | net 10900.00; `Vendor creates invoice` at c + 1 h | — | |
| R5-A | c 03-15; total 10000.01; approver BUY | R5 LOW OVER_LIMIT 0.01 | |
| R5-B | c 03-25; total 10000.00; approver BUY | — | |
| R5-C | total 10800.00; approver NULL | R5 HIGH NO_APPROVER 10800.00 | |
| R5-D | total 11500.00; approver `batch_fx` | R5 HIGH SYSTEM_APPROVER 11500.00 | |
| R5-E | total 25000.00; approver BUY | R5 HIGH OVER_LIMIT 15000.00 | |
| R5-P1 / R5-P2 | c 07-01 / 07-05; totals 9000.00 / 8000.00; both approver BUY, creator CRE, supplier S1 | R5 MEDIUM SPLIT 7000.00 on `po.bpi.R5-P2` | |
| R5-P3 / R5-P4 | c 08-01 / 08-20; 9000.00 / 8000.00; approver BUY | — | |
| R5-F | status PENDING_APPROVAL; approver NULL | — | |
| R6-A | TWO_WAY; q 10, p 20.00; `Change Approval for PO` 03-02; `Change Price` 03-04 before 20.00 after 23.00 | R6 LOW 30.00 | |
| R6-B | TWO_WAY; q 1, p 50.00; approval 03-02; price 03-04 50.00 → 51.00 | — | |
| R6-C | TWO_WAY; q 1, p 60.00; approval 03-02; price 03-04 60.00 → 61.01 | R6 LOW 1.01 | |
| R6-D | TWO_WAY; q 1, p 70.00; approval 03-02; price 03-04 70.00 → 63.00 | — | |
| R6-E | TWO_WAY; q 10, p 20.00; price 03-02 20.00 → 23.00; approval 03-04 | — | |
| R6-F | q 10, p 20.00; approval 03-02; GR 03-03 200.00; price 03-04 20.00 → 23.00 | — | |
| R6-G | TWO_WAY; q 5, p 400.00; approval 03-02; price 03-04 400.00 → 640.00 | R6 HIGH 1200.00 | |
| R7-A | no requisition | R7 LOW NO_REQUISITION | |
| R7-B | (defaults: requisition c − 1 d) | — | |
| R7-C | requisition REJECTED at c − 1 d | R7 HIGH REJECTED | |
| R7-D | c 08-01; requisition created 08-04T10:00 | R7 MEDIUM CREATED_AFTER_PO | 08-02: R7 LOW NO_REQUISITION |
| sim SIM-E | requisition REJECTED (the only one) | R7 HIGH REJECTED | |
| R8-A | TWO_WAY; invoice 05-01 4400.00, due 2018-05-31; payment 05-31T23:00 | — | |
| R8-B | TWO_WAY; invoice 05-01 4800.00, due 2018-05-31; payment 06-01T00:30 | R8 LOW (1 day) 4800.00 | |
| R8-C | TWO_WAY; invoice 05-01 5300.00, due 2018-05-31; payment 07-15 | R8 HIGH (45 days) 5300.00 | |
| DQ-A | requisition and its event at 1948-01-26T00:00:00Z | DQ1 LOW TS_PRE_2018 | |
| DQ-B | `Vendor creates debit memo` event at 2020-02-01T00:00:00Z (`FUTURE`) | DQ1 LOW TS_FUTURE | 2019-01-01: — |
| DQ-C | two `Change Quantity` events, both 02-10T09:00 (`TIED`) | DQ1 LOW TS_TIED | |
| DQ-D | c = 2018-01-01T00:00:00Z; no requisition | R7 LOW NO_REQUISITION (no DQ1) | |
| sim SIM-R1 / SIM-R2 | invoices `inv.sim.FXI9.SIM-R1` and `inv.sim.FXI9.SIM-R2` (source id `FXI9` reused), each = net, each with a sim GR; plus a pre-loaded loader-style DQ1 row per invoice (`rule_version 'loader-1'`, OPEN) | DQ1 MEDIUM REUSED_SOURCE_ID on both (adopted) | |
| LC-A | net 11200.00; GR 02-10 5600.00; invoice 02-12 11200.00; GR 02-20 5600.00 | — | 02-15: R1 HIGH GAP 5600.00; then end: RESOLVED (engine); back to 02-15: REOPENED |

Totals at end: R1 4, R2 2, R3 4, R4 2, R5 5, R6 3, R7 5, R8 2, DQ1 7 = **34** exceptions, all OPEN.
`ts_quality` in the fixture must equal what the 3.7 rules give (`PRE_2018` < 2018-01-01, `FUTURE` ≥
2020-01-01, `TIED` = same item and timestamp); a fixture self-test recomputes it.

### 8.3 Expected Declare violations at end

D2: R2-A, R2-B, R2-C. D6: R7-D. Nothing else (BPI items only).

### 8.4 Equivalence with §4.1 on the 50 public cases

| Cases | Why §3 gives §4.1's result |
| --- | --- |
| P-R1-1/2/3, C-R1-1/2 | One GR and one invoice, both visible at end: the L5 condition holds, gap compared with `> T` exactly |
| C-R1-3 | Consignment without invoice: no R1 row (§4.1 skips the flow) |
| P-R2-1/2/3, C-R2-1, P-DQ-3, C-DQ-2 | GR exists and is visible: L5 reduces to "first clear < first GR"; ties do not fire |
| C-R2-2 | TWO_WAY: skipped by both |
| P-R3-1/2, C-R3-1/2/3 | Same thresholds; entity basis needs a shared LE (C-R3-1 has different LEs) |
| P-R3-3 | Fires only with leading zeros stripped (L7, CR1 aligns the trainer) |
| P-X-1 | Entity basis; fires with `resolve_entities=true` (L8) |
| P-X-2 | R3 as P-R3-1; R6 as P-R6-1 (no GR or invoice before the price event) |
| P-R4-1/2/3, C-R4-1, C-R4-2 | Same evidence rule; a non-OK evidence event routes to DQ1 |
| P-R5-1/2/3, C-R5-1 | Same over-limit rule; split with different approvers fires less than any single-approver reading, so no control gains a fire |
| C-R5-2, P-X-3 | One approver: `greatest(lim, lim) = lim` |
| P-R6-1/2/3, C-R6-1/2/3 | Same; strict `> T` on the value impact; decreases never fire |
| P-R7-1/2/3, C-R7-1, P-DQ-1, C-DQ-1 | BPI branch of §3.8 = §4.1 |
| P-R8-1/2/3, C-R8-1/2 | Same UTC date comparison |
| P-DQ-2 | The 2020 invoice is visible at `end` |

## 9. Gate 4

### 9.1 Checks mapped to the kit's gate text

Kit text (BUILD_PLAN Gate 4): *public planted set: recall reported per rule; 0 false positives on
controls (or each listed in the miss log); deterministic results across two runs.* DESIGN §6 and the
caller's constraints add G4.4–G4.12. `make gate4` runs, on the dev database after Gate 3 planting:
`logic --as-of end --resolve-entities false --export data/work/logic/gate4-noer.jsonl`, then
`logic --as-of end --export data/work/logic/gate4-a.jsonl`, `logic --as-of end --export …gate4-b.jsonl`,
`logic --as-of end --engine reference --export …gate4-ref.jsonl`, then `pytest tests/gate4`, then
(trainer repo, by hand) `score.py` on `gate4-a.jsonl` and `gate4-noer.jsonl`.

| Check | Kit text / source | Pass condition | How |
| --- | --- | --- | --- |
| G4.1 | "recall reported per rule" | The scorer prints recall for R1–R8, DQ and X; target 3/3 each with `resolve_entities = true`; every miss has a miss-log row. P-X-1 with `false` is reported as an entity-resolution miss (expected) | `trainer/ct_trainer/score.py` (4.19) |
| G4.2 | "0 false positives on controls (or each listed in the miss log)" | `controls_fp 0/20`, or each FP in `trainer/MISS_LOG.md` with its cause | scorer |
| G4.3 | "deterministic results across two runs" | Second end run: every rule `opened = updated = resolved = reopened = 0`; `sha256(gate4-a) == sha256(gate4-b)`; also `== sha256(gate4-ref)` (Zen = twin); fixture path test of 4.18 green | `tests/gate4/test_gate4_determinism.py` reads `ops.logic_run` and the files |
| G4.4 | DESIGN §6 "fixtures in CI" | All `rules/tests/*.cases.json` pass in `make test`; manifest SHAs match | 4.4 tests (CI) |
| G4.5 | ONTOLOGY_REQUIREMENTS §6 (sim exercises) | Sim R1 fired item set = the items of the loader's 67 HOLD invoices (MISSING_GOODS or GAP); sim R8 fires 0; the 83 loader DQ1 rows adopted (status OPEN, rule_version `DQ1-…`), 0 duplicates | `test_gate4_sim.py` |
| G4.6 | Provenance (constraint; DESIGN §6 "every feature carries its sources") | Every exception has a detail row; every `features` key has a `feature_classes` entry; `relies_on_synthetic` is true exactly when a class is `synthetic`/`assigned_for_teaching`; every `ont.exception` row from the engine has `_src_system 'ct'`, a `_load_id` of an `ops.logic_run`, and `_ont_hash = hash_row("Exception", row)`; every `feat.*` column has a `feat.property` row | `test_gate4_provenance.py` |
| G4.7 | No ERPNext writes outside `actions/` (constraint) | No module under `logic/` imports `httpx`, `requests`, `urllib.request`, `frappe`, `ct_actions` or `ct_dataplane.connectors.erpnext`; `ct_logic` holds no grant on `raw`/`stg`/`trainer` and no write on ont except `exception` and the four supplier columns (catalog query) | `test_gate4_boundaries.py` (AST scan + `has_table_privilege`) |
| G4.8 | Untrusted content is data (constraint) | Engine inputs are only the keys declared in each JDM input list (allowlist check per candidate); no free-text column (`description`, `notes`, `name`, `invoice_number`) is an engine input; `reason` comes only from the tables' fixed strings; pm4py imported only in `ct_conformance` | `test_gate4_boundaries.py` |
| G4.9 | Coverage ≥ 85 % (constraint) | `pytest --cov=ct_logic --cov=ct_conformance` ≥ 85 % (root `fail_under`) | `make test` |
| G4.10 | DESIGN §6 volume target | Report written: fires per 1,000 items per rule and source; open PO groups at end per analyst; if > 200 per analyst, the ADR records it with the top rules (no semantic tuning, L32) | `report.py`; test checks the file exists and parses |
| G4.11 | DESIGN §6 lead-time | Report with MAE, P90 coverage, baseline MAE, `shipped`; predictions written only if shipped | `test_gate4_leadtime.py` reads `data/work/models/leadtime-report.json` |
| G4.12 | DESIGN §6 risk scorecard | Every supplier has a snapshot at end; contributions sum to the score; `ont.supplier.risk_score` = snapshot score; scores in 0–100 | `test_gate4_risk.py` |

Gate 4 passes when G4.1–G4.12 hold; numbers (recall per rule, FP count, run times, RAM, inbox volume)
go into ADR-18 and the RUNBOOK. Counts only — no answer key content in the public repo.

### 9.2 Scorer matching (trainer repo; the public repo never sees the key)

For each case of `answer_key.json`: map its targets to items and POs through `ont` (as `ct_trainer`):
invoice → its `po_item_id`; GR → `po_item_id`; event → items of its `event_object` rows with qualifier
`item`; requisition → `po_item_id` (and the PO of `purchase_order_id` for sim); PO → its items; item →
itself. **Hit** for a planted case of rule r: an exported exception with `rule_id = r` (`DQ1` for P-DQ-*;
the case's listed rules for P-X-*, all must hit), status not RESOLVED, and `item_id` in the case items
(R5: `po_id` in the case POs; R3: `subject_key` is one of the case's invoices). **Control FP**: any
exported non-RESOLVED exception of the control's rule on its items/POs. A case flagged
`requires_entity_resolution` that misses in the `false` run is reported separately and is not a Gate
failure. Output: counts per rule; `--show` adds case ids; JSON run record and miss log as §7.1 (4.19).

## 10. Budgets, stop rules and risks

| Budget (full data, dev box) | Limit | Stop rule |
| --- | --- | --- |
| `item_facts` rebuild | < 5 min | > 10 min or RSS > 3 GiB → stop, report the plan (`EXPLAIN ANALYZE`) to the lead |
| R3 pairs | < 2 min | > 4 min → stop; candidate change is a tighter amount band index, decided by Opus |
| Full tick (all rules, risk, declare, export) | < 10 min | > 20 min → stop |
| Python RSS | < 3 GiB | streaming (`itersize`) is mandatory |
| Lead-time training | < 5 min | > 10 min → halve `num_boost_round` and record it |
| pm4py lab per flow | < 10 min | variants limit lowered, recorded |

| Risk | Mitigation |
| --- | --- |
| zen-engine 2.1 JDM spelling differs from §7.1 | 4.0 probe first; twin engine keeps the semantics checkable |
| Activity names differ from §3.1 | 4.0 measures; `activities.json` is the only place to change |
| Planting order (Gate 3) not merged when Phase 4 starts | Waves 0–D use the scratch fixture only; Gate 4 waits for Gate 3 |
| Real (unplanted) BPI dirt inflates fires | Expected; reported as volume (G4.10), not tuned (L32) |
| Planted rows keep their load ids | Fingerprint uses content (L19), so features rebuild |
| LightGBM not better than the baseline | Model is not shipped (L27); Gate still passes on the report |
| Answer-key leakage | Scorer lives in the trainer repo, prints counts only; `ct_logic` has no `trainer` grant (4.2 test) |

## 11. Change requests and ADR-18

**Change requests outside `logic/`** (each a separate small commit by the owning task):

- **CR1** (trainer repo, task 4.19): `trainer/ct_trainer/rules.py` R3 number normalisation strips
  leading zeros of the digit run, matching L7 (P-R3-3).
- **CR2** (trainer repo, 4.19): new `score.py` and its tests.
- **CR3** (`docs/ONTOLOGY_REQUIREMENTS.md`, 4.23): §4 statuses for R1/R7/R8 and the tolerance; §7 item
  closed.
- **CR4** (bridge, deferred to Phase 5 planning, no Phase 4 change): the bridge's exception slice will
  read `ops.exception_detail` for evidence; recorded only.
- No change to the pack (`packs/p2p/`), to migrations 0001–0010, or to ERPNext.

**ADR-18 "Logic layer"** (4.23) records: L1–L33 (one line each with the reason), the measured numbers of
§10, the Zen vs twin parity result, recall and FP counts from §9 (counts only), the inbox volume, the
lead-time ship decision, and the risk factor weights.
