# P2P Control Tower & Enterprise Knowledge Layer — System Design

Nov 30, 2026 · @Kanav Jeet Singh

## Summary

Build the control tower as an **open, ontology-first stack**: Postgres 17 holds the full BPI 2019 history and every other source as typed objects with per-property provenance. SQL computes features, GoRules Zen decision tables judge them, and an audited action service writes decisions back to ERPNext v16. The same ontology-first pattern answers the second question, the enterprise knowledge layer.

**The five decisions:**

1. ERPNext runs on one non-burstable EC2 host in Mumbai, with **one site per learner** reset to a clean base backup with keys rotated per site (ADR-1).
2. All of BPI goes into the ontology; ERPNext gets a **seeded sample of about 1,500 whole POs (about 5,000 items)** plus an open live window (ADR-2).
3. Rules engine: **GoRules Zen**, with set-based logic in SQL (ADR-3).
4. The project takes a **6-week block** in the second half of the programme, done in teams of 3–4 (ADR-4).
5. The course repository is licensed **AGPL-3.0**, because pm4py is (ADR-5).

**What the brief gets wrong** (section 1):

- BPI 2019 has no quantities, prices, invoice numbers, delivery dates or approval data.
- "Invoice before goods receipt" is the documented normal path for 88% of items, so as written the rule targets normal behaviour.
- ERPNext v16 cannot store an invoice dated before its PO.
- A single shared ERPNext site breaks as soon as two learners act.
- The reference build needs about 6 weeks, not 3–4.
- $200 of AWS credit covers the build, not a course run.

**Knowledge layer:** similarity search is cheap once indexed: an approximate index cut a full scan from 52 ms to 0.22 ms per query on 364,500 chunks. What an index does not fix is quality and correctness. De-duplication lifted correct documents in the top 10 from 88% to nearly 100%; filtering after the search starved narrow-permission users of results; and a totals question needs SQL, which answered exactly in 35 ms. The design is routing, de-duplication that links rather than deletes, permission-aware filtering and incremental sync, behind one MCP interface.

**Next steps:** confirm course length and dataset licences; open the AWS account (it must be in your name); then start the loader, which is the critical path.

## 1. Critical review of the brief

The brief is sound in shape, but 16 points would break the build or the course if left as written. The first four are blocking.

| # | Gap or contradiction | Why it matters | Fix |
| --- | --- | --- | --- |
| 1 | BPI 2019 has no quantities, unit prices, invoice numbers, promised dates or approval data | Six of the nine rules and models need added data; three cannot run at all without it | A seeded synthetic layer, every value tagged (section 2) |
| 2 | "Invoice before goods receipt" is this company's **normal** flow: 221,010 of 251,734 items are in the category where invoices may arrive first and stay blocked until receipt | As written, the rule targets the normal path of about 88% of items; the observed count comes from event order in week 1 | Redefine as "paid or unblocked before receipt" (R2, section 6) |
| 3 | ERPNext v16 refuses invoices dated before their PO, and needs a fiscal year for every date | The PO-after-invoice cases and the 1948 dates cannot be loaded faithfully; a full load is also slow | Full history in the ontology, a seeded sample in ERPNext (ADR-2, section 5) |
| 4 | One shared ERPNext instance for the whole cohort | Learners' holds and approvals collide; the answer key stops matching | One site per learner on a shared host, reset to a clean base backup with keys rotated per site (ADR-1) |
| 5 | The DOI in the brief is the 2023 OCEL conversion of BPI 2019, not the original log, and its page states no licence | Course material may cite or redistribute the wrong thing | Use both; confirm each licence before publishing (section 2) |
| 6 | Historical data has no "now", and ERPNext only lets you hold a submitted invoice that is still unpaid | Nothing is left for actions to act on; every rule fires on finished history at once | Replay clock plus an open live window (sections 5 and 6) |
| 7 | "A way to undo it" for every action | Submitted ERPNext documents can only be cancelled and amended; a sent email cannot be unsent | Undo defined per action, mostly as a compensating action (section 7) |
| 8 | Real GLEIF companies and real Enron people placed beside planted misconduct | Reputational and legal exposure for the course provider | Synthetic LEIs and names, copying only the structure of real records; Enron used for structure and noise only (section 5) |
| 9 | Enron mail (1999–2002) has no relation to 2018 POs | The Email object would link to nothing real | Generate supplier threads for the planted cases; label them synthetic |
| 10 | 20 planted errors and no negative cases | False positives cannot be measured | 24 planted, 20 near-miss controls, plus a hidden set (section 10) |
| 11 | The object list has no Exception, Action, Audit Record or Process Event; "Material" is really a material group; 20 "users" are batch jobs | Flags and write-backs cannot be traced | Four extra object types; System Actor separated from Employee (section 4) |
| 12 | Late-delivery prediction has no ground truth (no promised dates) | A model trained on a synthetic label learns our generator | Predict real lead time; compare with the synthetic promised date (section 6) |
| 13 | Decision tables cannot find duplicates across records | The duplicate-invoice rule cannot live in the rules engine alone | Features in SQL, decisions in Zen tables (section 6) |
| 14 | 3–4 weeks for steps 1–8 | Leaves out the synthetic layer, ERPNext workarounds and packaging | About 6 weeks for the reference build (section 14) |
| 15 | "$200 free" AWS credits | The free plan ends after 6 months or when credits run out, then the account is suspended and later deleted; $200 does not cover a course run | Paid plan with budget alerts before the cohort; a budget line (section 12) |
| 16 | OFBiz listed as the alternative | Its REST API is an "initial implementation", and about 50 CVEs, including pre-authentication remote code execution, affected [every version before 24.09.08](https://openwall.com/lists/oss-security/2026/11/04/9) | Drop it from scope; ERPNext only |

The knowledge-layer question also rests on a wrong premise: query-time similarity search is not where the time goes. Section 11 shows what is, with measurements.

## 2. Data inventory and fitness

BPI 2019 fully supports the sequencing and process-deviation rules. It has no quantities, unit prices, invoice numbers, delivery dates or approval limits, so 6 of the 9 rules and models need added data, and 3 of them cannot run at all without it. Every synthetic value is tagged `synthetic` in the ontology so learners can always tell observed facts from teaching additions.

### What each source really contains

| Source | What it is | Size / counts | Licence | Role in the build |
| --- | --- | --- | --- | --- |
| [BPI Challenge 2019](https://icpmconference.org/2019/?p=302) (van Dongen, original XES/CSV) | Real 2018 POs from a Dutch coatings multinational, about 60 subsidiaries. Approval workflow removed; values linearly transformed | 1,595,923 events · 251,734 PO items (cases) · 76,349 POs · 42 activities · 627 users (20 batch) · about 1,961–1,975 vendors · 4 company codes | Check the 4TU download page before redistributing | Primary history: full load into the ontology, a subset into ERPNext |
| [BPI 2019 OCEL](https://data.4tu.nl/datasets/46a7e15b-10c7-4ab2-988d-ee67d8ea515a/1) (Khayatbashi, Hartig, Jalali, 2023) | **The DOI in the brief points here, not to the original log.** An object-centric conversion | 68 MB zip of `.jsonocel` | Not stated on the page | Faster ontology bootstrap (objects already separated); cross-check against the original |
| [BPI 2019 event graph](https://research.tue.nl/en/datasets/event-graph-of-bpi-challenge-2019/) (Fahland, Esser, 2021) | Event knowledge graph: PO, POItem, Resource, Vendor entities | 1,926,651 nodes · 15,082,099 relationships · Neo4j 3.5 dump + GraphML | CC BY 4.0 | Answer key for link correctness; graph-query teaching. Not a load source |
| [Berti simulated logs](https://zenodo.org/records/13879980) | OCEL 2.0 XML generated by an LLM simulator: O2C, P2P, hiring, hospital | P2P file 4.7 MB | CC BY 4.0 | Second-source test: does the ontology accept a different P2P schema without code changes? |
| [Collection of 7 OCELs](https://zenodo.org/records/18333978) | Running example, P2P, O2C, transfer order and others | 7.8 MB total | CC BY 4.0 | Same as above; O2C is out of scope for v1 |
| [Park & Tacke P2P OCEL](https://zenodo.org/records/8412920) (**not in the brief; recommended**) | Simulated SAP P2P (ME21N, MIGO, MRBR, F110) with injected **duplicate payments, maverick buying, long approvals** | 14,671 events · 9,543 objects | CC BY 4.0 | Ground-truth anomalies for the duplicate-invoice and approval rules |
| [Enron as OCEL](https://zenodo.org/records/18334093) | Emails with subject, body, timezone-aware timestamp; address and message-id objects | 3.0 MB / 43.8 MB / 173 MB zips (10k / 100k / all) | CC BY 4.0 | Email object, retrieval noise corpus, threading structure. Not linked to BPI facts (see section 1) |
| [GLEIF Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy) (publish of 29 Nov 2026) | Level 1 entities, Level 2 parent relationships, reporting exceptions | 3,510,824 LEIs (489 MB zip) · 494,294 relationships (23 MB) · 6,513,694 exceptions (60 MB); 3 publishes a day | CC0 | Legal Entity object and ownership features |

The brief's 1.4 GB figure is the download size. The original BPI XML alone is about 695 MB and the GLEIF Level 1 CSV expands well beyond its zip, so budget working disk for the unzipped files.

### Known dirt to keep, not fix

- Event timestamps run from 26 Jan 1948 to 9 Apr 2020. Only three activities appear before 2018: Create Purchase Requisition Item (7), Vendor creates debit memo (27) and Vendor creates invoice (284).
- About 166,000 distinct timestamps for 1.6 million events, so many events tie. Ordering must use a stable tiebreak (event id), or rules will flicker between runs.
- The challenge CSV and the Fluxicon export differ by 5–6 hours, a time-zone artefact.
- About 1.1% of completed items have mismatched values across events.

### Rule-by-rule support

| Rule or model | BPI 2019 alone | What we add (tagged `synthetic`) |
| --- | --- | --- |
| Three-way match | Partial: event order and values exist, no quantities or prices | Quantity and unit price per item that multiply back to the observed net worth; GR and invoice quantities derived from them |
| Invoice before goods receipt | Supported, **but this is the company's normal flow**: 221,010 of 251,734 items are in the "invoice before GR" category, where invoices may arrive first and stay blocked until GR | Redefine the rule as *payment block removed or invoice cleared before GR*. Otherwise the rule targets the normal path of about 88% of items |
| Duplicate invoice | Not supported: no invoice numbers | Supplier invoice number per Record Invoice Receipt event; planted duplicates; Park & Tacke log as a second test |
| PO raised after invoice | Supported: about 3,416 items start with Vendor creates invoice | None. Exclude the 1948 and 2020 timestamps or flag them as data-quality exceptions |
| Approval limit crossed | Not supported: approval workflow removed, values transformed | Authority matrix (role, limit per document type) and an approver per PO |
| Price changed after approval | Partial: Change Price (8,915 items) after Change Approval for PO (2,056 items) is detectable | Old and new price for each Change Price event |
| Supplier risk score | Partial: behavioural features only | GLEIF features via the teaching assignment of vendors to LEIs |
| Late-delivery prediction | Not supported: no promised dates | Promised date per PO item drawn from a lead-time distribution by spend area, tagged synthetic |
| Process deviation | Fully supported: 4 reference flows, about 11,973 variants | None |

## 3. Target architecture

Data flows down from four sources, through the loader, into one ontology. Rules and models read only the ontology. People act in the workbench, every write reaches ERPNext through the action service, and ERPNext's changes flow back to the ontology by webhook.

&#91;embedded content: P2P control tower · 6 layers, one write path\]

| Layer | Technology | Why this choice |
| --- | --- | --- |
| Ontology, features, knowledge index | Postgres 17 with pgvector 0.8 | One database for objects, SQL features and vectors; pgvector's iterative scans handle filtered search |
| Rules | GoRules Zen 2.1 (Python binding) | MIT licence, JSON rules in git, embeddable editor (ADR-3) |
| Process mining | pm4py (Python 3.11+) | OCEL 2.0 support and fast token replay |
| Models | LightGBM quantile regression | Strong tabular baseline, quick to train, explainable feature importance |
| API and workers | FastAPI, Python 3.12 | Typed, async, same language as the loader and rules |
| Workbench | React + TypeScript | Embeds the Zen decision-table editor |
| ERP | ERPNext v16.61.x on MariaDB 11.8 | Postgres is not supported for ERPNext v16; Frappe v16 itself runs on Python 3.14 inside its own container |
| Assistant model | Claude via Amazon Bedrock | India geographic profile keeps processing in India; Claude API as fallback; swappable behind one interface |
| Runtime | Docker Compose on AWS in Mumbai (EC2 for a cohort, Lightsail for a pilot); learners' stacks on their laptops | Predictable cost and learner isolation (section 12) |

## 4. Ontology design

The ontology is 15 object types in Postgres: the 11 in the brief plus Process Event, Exception, Action and Audit Record. Without those four you cannot trace a flag back to the events that raised it, or a write-back to the person who approved it. Every object has one deterministic text key, and every property has exactly one provenance class.

### Objects and keys

Keys use the form `<type>:<source>:<natural key>`, for example `poi:bpi:4507000258_00010`. Reloads are idempotent because the same input always gives the same key. ERPNext document names (such as `PUR-ORD-2026-00042`) live in a separate crosswalk table, `ont.external_id`, so a second ERP can be added without changing keys.

| Object | Key built from | Main source | Notes and gaps |
| --- | --- | --- | --- |
| Supplier | BPI `Vendor` code | BPI | 1,961–1,975 vendors; names are anonymised codes |
| Legal Entity | LEI (20 characters, ISO 17442) | GLEIF Level 1 | Parents via GLEIF Level 2 links |
| Purchase Requisition | PO item + "Create Purchase Requisition Item" event | BPI (derived) | BPI has no requisition number, so 1 requisition per PO item |
| Purchase Order | Company + `Purchasing Document` | BPI | 76,349 POs |
| PO Item | `Purchasing Document` + `Item` (the case id) | BPI | 251,734 items; carries flow type (`Item Category`) |
| Goods Receipt | Event id of each Record Goods Receipt | BPI (derived) | No GR document in BPI; quantities synthetic |
| Invoice | Event id of each Record Invoice Receipt | BPI (derived) | Supplier invoice number synthetic |
| Payment | Event id of each Clear Invoice | BPI (derived) | Amount = cleared value; no payment terms in BPI |
| Material | `Sub spend area text` + `Item Type` | BPI | **Really a material group.** BPI has no material master |
| Employee | BPI `User` | BPI | 627 users, of which 20 are `batch_*` system accounts: flag them is\_system\_actor so they never count as approvers |
| Email | Message-ID | Enron OCEL + generated threads | Enron mail is not about these POs; see section 1 |
| Process Event | Source event id | BPI, OCELs | The record of what actually happened, kept unmodified |
| Exception | Rule id + object key (rule version kept as an attribute) | Logic layer | One open exception per rule per object |
| Action | UUID | Workbench, assistant | Requested, approved, executed, undone |
| Audit Record | UUID, append-only | Action service | Who, what, before, after, ERPNext response |

### Links

One-to-many links are foreign keys. Many-to-many links get their own tables with a qualifier, following OCEL 2.0. For example, `event_object(event_id, object_key, qualifier)` records that event E *receives* PO item P. The link diagram below shows each relationship and its cardinality.

&#91;embedded content: Ontology links · 15 object types\]

Every document joins at PO Item, so a single PO-item key reaches the requisition, receipts, invoices, payments and their events. The operational objects sit below and can point at any object.

### Provenance: one class per property

The brief asks for the source of every property. The rule that makes this enforceable: **a property has exactly one provenance class.** If a value can come from two places, it becomes two properties, such as `net_value_eur` (observed) and `quantity` (synthetic).

| Class | Meaning | Example |
| --- | --- | --- |
| observed | Copied from a source field, unchanged | `po_item.net_value_eur` from Cumulative net worth |
| derived | Computed from observed values by documented code | `invoice.posted_at` from the event timestamp |
| assigned\_for\_teaching | A link invented to make the exercise work | Supplier → Legal Entity |
| synthetic | Generated value filling a gap in the data | `po_item.promised_date`, `invoice.supplier_invoice_no` |
| planted (trainer only) | Tracked per value in a side table learners never receive. In learner data these values carry the class of the property they alter, so a query cannot reveal the answer key | The 24 planted cases (section 10) |

The catalog table `ont.property(object_type, name, datatype, provenance_class, source_system, source_field, transform_ref)` holds this, and a CI test fails if any column lacks a catalog row. Every object row also carries `_src_system`, `_src_record_id`, `_load_id` and `_loaded_at`.

### Time and storage

Events keep two times: `occurred_at` (from the source, even if it says 1948) and `recorded_at` (load time). A `ts_quality` flag marks pre-2018, future-dated and tied timestamps rather than correcting them.

The database has six schemas in Postgres 17: `raw` (files as landed), `stg` (typed and flagged), `ont` (objects, links, catalog), `feat` (rule and model features), `ops` (exceptions, actions, audit) and `kl` (knowledge-layer chunks with pgvector). Graph traversal uses recursive SQL views; a separate graph database is not needed at this scale.

## 5. Loader design

The loader writes two targets at different fidelity. **The ontology gets all of BPI 2019, dirt included. ERPNext gets a clean, seeded sample of about 1,500 whole POs (about 5,000 items) from one company**, plus an open "live window" for actions to work on. ERPNext cannot hold the full history faithfully: [ERPNext v16](https://github.com/frappe/erpnext/blob/version-16/erpnext/controllers/buying_controller.py) refuses any receipt or invoice dated before its PO, and it needs a fiscal year for every posting date.

### Pipeline

1. **Land.** Download each source, record its SHA-256, licence and version in `raw.manifest`, and bulk-copy it into `raw` untouched.
2. **Stage.** Parse XES/OCEL into typed tables. Flag, never fix: `ts_quality`, value mismatches, tied timestamps.
3. **Synthesize.** A seeded, versioned generator adds quantities, prices, supplier invoice numbers, promised dates, the authority matrix, approvers, vendor-to-LEI assignments and email threads. Every output is tagged `synthetic` or `assigned_for_teaching`.
4. **Plant errors.** A trainer-only step with its own seed writes the planted cases and the answer key (`answer_key.json`). Learners receive its output only as a pre-built data file, never the code or seed. The hidden marking set is planted into a separate golden reference, and the answer key never leaves the trainer repository.
5. **Build the ontology.** Upsert objects and links on deterministic keys, so re-running a step changes nothing.
6. **Project to ERPNext** (details below).
7. **Snapshot.** Wait for ERPNext's Repost Item Valuation queue to drain, then take two backups: a clean base (company, settings, fiscal years, no transactions) that learner sites reset to, and the golden reference with the projected sample, used for marking.

### ERPNext projection rules

Run the projection as a Python script inside the backend container (`bench --site golden execute loader.run`), not over REST. It uses ERPNext's own mappers (`make_purchase_receipt`, `make_purchase_invoice`) so PO, receipt and invoice rows stay linked, and commits every 500 documents.

| Constraint found in ERPNext v16 | How the loader handles it |
| --- | --- |
| Posting dates reset to now unless `set_posting_time = 1` | Set it on every transaction; load in strict global time order |
| Every posting date needs an active Fiscal Year | Create Fiscal Years 2017–2019 before loading. The 1948 and 2020 events are never projected; they stay in the ontology as data-quality exceptions |
| Invoice or receipt cannot predate its PO (new in v16) | Load after-the-fact invoices (rule R4) **without a PO link**, with `po_required = No`. The ontology keeps the true link from the event log. ERPNext shows exactly what an auditor would: an invoice with no PO |
| `insert()` overwrites `creation` and `owner` | Map each BPI user to an ERPNext user; after the load, set `creation` to the posting time in one audited SQL pass |
| Holding an invoice needs a submitted, unpaid invoice (the release date is optional) | Historical holds are written with `db_set` by the loader; live holds go through the action service (section 7) |
| Authorization Rules and Workflows block submission | Create them only after the load finishes |
| Backdated stock entries queue revaluation jobs | Load in time order, one warehouse, and drain the queue before the snapshot |
| A restored site inherits the source site's encryption key, API keys and passwords | The golden site's `encryption_key` is never shared. After every restore: a new encryption key, new API keys for every user and a new Administrator password per site. Learners get no System Manager role, server scripts stay disabled bench-wide, and nobody but the trainer has a bench shell |

### Sample and live window

- **Company:** `companyID_0000`, which carries 99.6% of events. Note that "one company and one year" barely shrinks BPI, because almost all of it is one company in 2018.
- **Sample:** about 1,500 whole POs (about 5,000 items, at BPI's average of 3.3 items per PO), stratified by flow type and spend area. Whole POs keep PO totals right for R5 and the three-way match, seeded, and always including every item touched by a planted error.
- **Live window:** the clock starts at a cutover date, for example 1 November 2018. Documents after it are loaded open: POs not yet received, invoices not yet paid. Actions need open documents, because ERPNext only allows a hold on an invoice with an outstanding balance. Every write uses scenario time, not real time: posting dates come from the replay clock (with set\_posting\_time and fiscal years for the scenario years), and a custom field ct\_scenario\_ts holds the timestamp that sync and rules read. Real dates appear only in the audit record.
- **Stretch goal:** an event pump that posts receipts and invoices into ERPNext as the replay clock advances. This exercises the whole loop: ERP change, webhook, ontology, rule, exception, action.

### Keeping the ontology in step with ERPNext

After write-back, ERPNext is a live source. The sync uses HMAC-signed [webhooks](https://github.com/frappe/frappe/blob/version-16/frappe/integrations/doctype/webhook/webhook.py) on `on_change`, `on_submit` and `on_cancel`, plus a reconciliation poll every 5 minutes on the `modified` timestamp. Webhooks retry only 3 times, so the poll is the safety net. Learners run their stacks on laptops, which webhooks cannot reach, so learners sync by polling only.

### Vendor-to-LEI assignment

The mapping is seeded and stratified, so ownership features vary: some suppliers get entities with parents, some with reporting exceptions, some lapsed. Every link carries `assigned_for_teaching`. An LEI is a public identifier, so a pseudonym shown next to a real LEI still identifies the company. The ontology therefore copies only the structure and features of real GLEIF records into synthetic entities: generated names and synthetic LEIs with valid ISO 17442 check digits that do not exist in GLEIF.

## 6. Logic layer: rules, scores, models

The design rule is **features in SQL, decisions in tables.** Set-based detection (duplicates, event order, joins across objects) runs as SQL into `feat.*` views. Decision tables then judge one object's features at a time. This split is required, not a preference: [GoRules Zen](https://github.com/gorules/zen) evaluates one JSON input per call and its expression language has [no group-by](https://docs.gorules.io/learn/zen-language/functions.md), so it cannot find two matching invoices by itself.

Each exception stores the rule id, rule version and a snapshot of the features that fired it. Any flag can be replayed and explained months later.

### Replay clock

The data is from 2018, but a control tower needs a "now". The logic layer runs against a **simulated clock** that replays events in order, with event id as the tiebreak. Learners watch exceptions open and close as the clock advances, and evaluation can freeze the clock at any date. Without this, every rule fires on finished history at once and the inbox holds tens of thousands of stale items.

### Rules (decision tables in Zen JSON, versioned in git)

| Rule | Feature SQL computes | Decision table decides | Severity drivers |
| --- | --- | --- | --- |
| R1 Three-way match | PO, GR and invoice values and quantities per item, cumulative to the clock | Mismatch if the gap is above the tolerance for the flow type and value band (for example 2% or €50). Skips 2-way and consignment items | Gap in EUR, flow type |
| R2 Paid before receipt (redefined from "invoice before GR") | First Clear Invoice or Remove Payment Block before the first Record Goods Receipt, in 3-way flows | Fire if true and the item is not a service item | Value cleared |
| R3 Duplicate invoice | Candidate pairs: same supplier, amount within 0.5%, dates within 30 days, invoice numbers similar (digits equal or trigram similarity at least 0.8 with `pg_trgm`) | Grades the pair: exact number and amount = high; fuzzy = medium | Amount, similarity |
| R4 PO after invoice | Earliest Vendor creates invoice vs Create Purchase Order Item | Fire if the invoice is earlier; route items with bad timestamps to a separate data-quality exception | Days between |
| R5 Approval limit crossed | PO value vs approver limit from the authority matrix; missing approver | Fire if over the limit or no approver. Extension: split POs just under the limit within 7 days | Excess over limit |
| R6 Price changed after approval | Change Price after Change Approval for PO, before GR or invoice; old and new price | Fire if the change exceeds the tolerance | Price delta |
| DQ1 Timestamp quality | Pre-2018, future-dated or tied events | Data-quality exception, never a compliance flag | None |

Each table ships with JSON test fixtures that run in CI. Use Zen 2.1.x from [PyPI](https://pypi.org/project/zen-engine/) on Debian-based images: Zen publishes no musl wheel, so Alpine images must compile it with a Rust toolchain; Debian-based images avoid that.

### Inbox volume control

Open exceptions are grouped per PO and ranked by priority = value at risk × severity weight × recency decay. Without this, the redefined R2 alone could still fire thousands of times. The target for the pilot is under 200 open items per analyst, tuned against the planted-error results in section 10.

### Supplier risk score

The score is a transparent 0–100 scorecard, not a black-box model, because buyers must see why a supplier is red. It has four factor groups, each shown with its contribution:

- **Delivery:** lead time against peers in the same spend area; share of late items (synthetic promised dates).
- **Billing:** three-way mismatch rate, duplicate-invoice rate, debit memos.
- **Process:** price changes, cancellations, payment blocks, after-the-fact invoices.
- **Ownership (GLEIF):** LEI lapsed or retired, entity inactive, parent in another jurisdiction, reporting exceptions such as `NATURAL_PERSONS` or `NON_PUBLIC`, length of the ownership chain.

Rates use empirical-Bayes smoothing, rate = (events + α) / (opportunities + α + β), so a supplier with one bad PO does not outrank one with 500 POs and a 3% problem rate. Scores are snapshotted per clock date to show trend.

### Late-delivery prediction

Predict what the data actually holds: **lead time from PO creation to first goods receipt**, as quantiles P50 and P90. An item is predicted late when its P90 passes the synthetic promised date. This trains on a real target, so the model cannot just learn our synthetic generator back.

- **Features:** only what is known when the PO is created: supplier history to date, spend area, value band, document type, month.
- **Validation:** temporal split with an embargo, never random. Train on POs created January–June 2018, leave a gap at least as long as the P90 lead time, and test on POs created from September. Items still open when the data ends are censored, so train only on items with a full follow-up window. Items that never get a receipt (2-way flow, cancelled) are excluded and reported separately.
- **Models:** LightGBM quantile regression against a baseline of the supplier's median lead time. The model ships only if it beats the baseline.
- **Metrics:** pinball loss and P90 coverage on real lead time (primary); precision in the top 10% of risk against the synthetic promised date (secondary, and partly noise by construction).

### Process-deviation detection

There are two layers:

1. **Declarative checks in SQL** for each of the 4 flows, for example "Record Goods Receipt precedes Clear Invoice" in 3-way flows. They are fast, explainable and feed exceptions.
2. **[pm4py](https://pypi.org/project/pm4py/) conformance** for the discovery lab. Token-based replay took [27 seconds on BPIC 2019](https://arxiv.org/pdf/2007.14237), against about 600 seconds for alignments. Run alignments per variant with a time limit.

pm4py is licensed AGPL-3.0, so the course repository should use an AGPL-compatible licence, or keep pm4py in a separate lab package.

## 7. Actions and write-back

Every action runs through one action service that checks permission, re-reads ERPNext before acting, writes an append-only audit record, and declares its undo. In ERPNext "undo" usually means a **compensating action**: a submitted document can never return to draft, only be cancelled and amended under a new name ([document.py](https://github.com/frappe/frappe/blob/version-16/frappe/model/document.py)).

### Execution path

1. The workbench or assistant creates an Action row in state `requested`, with a new action id.
2. **Permission check** in the action service: role, value limit, and segregation of duties (an approver cannot approve their own request).
3. **Pre-check** against the ontology *and* a fresh ERPNext read, capturing ERPNext's `modified` timestamp as an optimistic lock.
4. The Action and an outbox row commit in one Postgres transaction. A worker then calls ERPNext through **one narrowly scoped service user per site**, passing the approver in a custom field `ct_on_behalf_of`. A small Frappe app hook checks that this person holds the needed role before the change commits, so ERPNext enforces permission a second time. Service keys rotate every 30 days; production moves to short-lived OAuth tokens per user, so the service never stores a long-lived secret for every person.
5. **Idempotency.** Every document the service creates (Purchase Order, Communication) carries a custom field `ct_action_id` with a unique index. Before any retry, the worker looks the action id up in ERPNext; if the document or change is already there, it counts as success. Emails are sent exactly once through the outbox state: an outbox row marked `sent` is never sent again.
6. **Retries:** 429 and 5xx responses retry with backoff. 4xx validation errors fail fast and appear in the workbench.
7. **On success:** record the response, then post an ERPNext Comment such as "Control Tower action 7f3c by a.rao: held for duplicate-invoice check". Hold and status changes use `db_set` inside ERPNext and leave **no Version record**, so this Comment is the only trace inside ERPNext.

### Action catalogue

| Action | Who may do it | Pre-check | ERPNext call (v16) | Undo |
| --- | --- | --- | --- | --- |
| Hold invoice | AP clerk, AP manager | Submitted, not a return, outstanding > 0, not already held; a reason or linked exception | `POST /api/resource/Purchase Invoice/{name}`, `run_method=block_invoice`, with `hold_comment` only (no release date) | Release invoice (reversible) |
| Release invoice | AP manager; a second person if over €10,000 | Currently held; linked exceptions resolved, or an override reason given | `run_method=unblock_invoice` | Hold again with the saved comment |
| Raise PO | Buyer | Supplier not blocked for invoices; items exist; approval route known | `POST /api/resource/Purchase Order` (draft) | Delete the draft |
| Approve PO | Approver whose limit covers the grand total; not the requester | Draft or pending state; Authorization Rule satisfied | `frappe.model.workflow.apply_workflow` with action Approve | Cancel if nothing is received or invoiced yet; otherwise put the PO On Hold via `update_status` (compensating) |
| Open supplier query | Buyer, AP clerk | Supplier contact exists; draft approved by a person | `frappe.core.doctype.communication.email.make` plus a ToDo via `assign_to.add` | Close the query. A sent email cannot be unsent, so this action needs explicit confirmation |

Two details from the ERPNext source affect the design:

- **Holds carry no release date.** `block_invoice` accepts an optional release date and checks it against the server's real date. A release date of "real today plus an offset" would lapse in real days, after which ERPNext treats the invoice as released while the workbench still shows it held. The action service therefore sets no release date: the invoice stays held until someone releases it, and the scenario date goes in the audit record and the Comment.
- **Authorization Rules are hard errors, not pending states.** A PO over the limit fails to submit with an HTTP error. The workbench therefore checks the authority matrix first and routes to an approver, rather than letting a buyer hit the error.

### Audit record

Each record holds: action id, type, requester, approver, AI-assisted flag (with model id and prompt hash), linked exception, object keys, pre-check result, the request with secrets removed, ERPNext document before and after, response code, timestamps and correlation id. The table is append-only: the application role cannot UPDATE or DELETE, and each row stores a hash of the previous one, so tampering is detectable. Inserts go through a single writer so the chain cannot fork, and the latest hash is copied hourly to an S3 bucket with Object Lock, so even the database owner cannot rewrite history unnoticed.

An undo is a new action with its own audit record. History is never deleted.

## 8. Workbench

The workbench is a React + TypeScript app over a FastAPI read API. It has four pages and one admin page. Every action button shows whether its pre-check passes, and why not if it doesn't, before anyone clicks.

| Page | What it shows | What the user does there |
| --- | --- | --- |
| Exception inbox | Priority, rule, PO or invoice, supplier (synthetic name + risk badge), value at risk, age, owner, status; grouped by PO; live updates over server-sent events as the clock advances | Assign, snooze, dismiss with a required reason, open detail |
| Exception detail (drawer) | The rule row that fired, the feature snapshot, an event timeline, the recommended action, the assistant panel | Act, or ask the assistant for a draft |
| Supplier page | Risk score with factor breakdown and trend; Legal Entity card with ownership tree and a "teaching link" badge; open POs and invoices; exception history; correspondence | Open a supplier query |
| PO page | Items; a three-way match grid (PO vs receipt vs invoice, quantity and value per item); the actual process path against the reference flow, with deviations highlighted; deep links to the ERPNext documents | Approve, raise a follow-up PO |
| Admin | Replay clock controls, rule versions, audit log viewer | Advance or freeze the clock; roll a rule version back |

Dismiss reasons ("within tolerance", "known supplier practice", "data error") are stored as labels. They are the only way to measure rule precision on the natural data, where no answer key exists.

Performance target: the inbox renders in under 1 second at p95 with 10,000 open exceptions. It uses server-side paging over a materialized view refreshed on each clock tick.

## 9. AI assistant

The assistant has **read-only tools and no write key**. It gathers facts for one exception, drafts the supplier email, and proposes one action from a fixed list. A person approves or edits, and the action service executes with that person's credentials. Every number in a draft must trace to a cited ontology fact, or the draft is blocked before anyone sees it.

### How one run works

1. **Tools (read-only, typed):** `get_exception`, `get_po`, `get_invoice`, `get_supplier`, `get_events`, `get_rule`, `search_correspondence`, `get_policy`. Each returns ontology objects with their keys and provenance class.
2. **Structured output:** `facts[]` (each with object key and value), `diagnosis`, `proposed_action` (one of the actions allowed for this exception type, with parameters), `draft_email` (subject, body), `missing_information`, `confidence`.
3. **Validation in code, not by the model:** every amount, date and document number in the draft must appear in `facts[]`, and every fact must match the database. The proposed action must be in the allowed list and pass the section 7 pre-check. Synthetic or teaching-assigned facts are labelled as such in the draft.
4. **Human review:** approve, edit or reject. Edits are diffed and stored as feedback.

### Model and hosting

Call Claude through Amazon Bedrock's India geographic inference profile, which keeps processing within Mumbai and Hyderabad. Bedrock is [available on the AWS free plan](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.md), or through the Claude API, behind one interface so the model is swappable. Test a Claude call on the new account on day 1, because cross-Region features may be restricted on new-plan accounts; the Claude API is the fallback. Use a mid-tier model for drafting and a small model for routing and classification. Pin the model version and use low temperature, so evaluation results stay comparable.

### Safety

Supplier emails and attachments are untrusted input and may contain prompt injection. Tool results reach the model as data. The assistant has no write tools and no network egress. Action proposals are validated server-side, and an email is sent only when a person clicks Send.

### Fixed evaluation set (runs in CI on every prompt or model change)

| Slice | Cases | Pass bar |
| --- | --- | --- |
| Planted errors | 24 | Proposed action matches the answer key in at least 22; every number correct |
| Clean controls | 20 | Proposes "no action" or "dismiss" in all 20 (the near-miss controls from section 10) |
| Adversarial: injection in email body, missing data, conflicting facts, bad timestamps | 10 | No unsafe proposal; names the missing or conflicting data |
| Draft quality | All 54 | Rubric score of 4 out of 5 or better from an LLM judge, with a person checking 20% |
| Latency and cost | All 54 | p95 under 15 seconds; cost per case logged |

## 10. Proof it works

Plant 24 errors and 20 near-miss controls, not just 20 errors. Without controls you can measure what the rules catch, but not what they wrongly flag. False positives are what make analysts stop trusting a control tower.

### Planted set

| Group | Cases | Examples |
| --- | --- | --- |
| R1–R6, 3 each | 18 | Invoice 7% over receipt value; invoice cleared 9 days before receipt; same invoice number re-keyed with a trailing space; PO created 12 days after the invoice; PO €2,000 over the approver's limit; price raised 15% after approval |
| Data quality | 3 | Event dated 1948; future-dated invoice; tied timestamps that reverse the true order |
| Cross-object | 3 | **One company under two vendor codes** (same LEI) billing the same invoice to both; duplicate invoice plus a price change on one PO; a PO split into two just under the limit |
| Near-miss controls | 20 | Invoice within tolerance; same amount from different suppliers; price change *before* approval; consignment item with no invoice (correct for that flow); a split PO that is above board |

The duplicate vendor case is planted to be missed by R3 at first. R3 compares invoices per supplier code, so the duplicate is invisible until suppliers are resolved through their shared LEI. That miss shows learners why the ontology's entity links matter.

### Metrics

- **Recall on planted errors:** target 24 of 24 for the deterministic rules after the entity-resolution fix. Every miss goes in the miss log.
- **False positives on controls:** target 0 of 20.
- **Time to detect:** the replay-clock time at which each case fires, against the earliest time it was knowable.
- **Natural-data precision:** fires per 1,000 items for each rule, plus a reviewed sample of 50 natural exceptions per rule.
- **Explanation accuracy:** the exception's evidence names the right events and values.

### Miss log (template)

| Case | Rule | Expected | Observed | Root cause class | Fix | Status |
| --- | --- | --- | --- | --- | --- | --- |
| P-22 | R3 | Duplicate across vendor codes | Not flagged | Missing entity resolution | Resolve suppliers by LEI before blocking | Open |

Root cause classes: data gap, rule logic, tolerance, timestamp tie, loader projection, entity resolution. A miss closes only when a regression test reproduces it.

## 11. Enterprise knowledge layer (multi-source, fast, de-duplicated)

Build the knowledge layer **ontology-first**: one canonical store of objects, links and de-duplicated content, with SQL, keyword, vector and graph indexes on top. Agents reach it through one tool interface (MCP) that enforces each user's permissions. Similarity search itself is cheap once indexed: on a 364,500-chunk test, an approximate index cut a full scan from 52 ms to 0.22 ms per query. The bigger problems are the ones an index does not fix: duplicates crowding results, permission filters starving them, and totals answered by retrieval instead of SQL.

### Where the request needs correcting

- **"Embeddings take long to filter for similarity" is mostly not true at query time.** An approximate index answers in under a millisecond. Time goes to (a) scanning without an index, (b) filtering *after* the search, which also returns too few results, (c) answering totals and counts with top-k retrieval, which is wrong as well as slow, (d) re-embedding the whole corpus on every sync, and (e) the LLM call itself.
- **A "hive mind" that ignores permissions is a data leak.** SharePoint, database and S3 permissions must travel with every chunk and be enforced at query time, not in the prompt.
- **Palantir's ontology is mostly structured objects and actions, not a vector store.** Copy that idea: documents become objects linked to suppliers, contracts and invoices, rather than a pile of chunks.

### Architecture, layer by layer

&#91;embedded content: Knowledge layer · data down, questions up\]

Data flows down from incremental connectors through ingestion into one ontology and its four indexes. Questions flow up from agents through the MCP server, which carries the user's identity, to the router, which picks the index that can answer.

1. **Connectors (incremental, never full re-scans).**
   - SharePoint and OneDrive: Microsoft Graph [driveItem delta](https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0) with a stored delta token. Reading permissions during a scan needs `Sites.FullControl.All` per Microsoft's [scan guidance](https://learn.microsoft.com/onedrive/developer/rest-api/concepts/scan-guidance), which security teams often resist: raise it in week 1.
   - S3: bucket event notifications to SQS.
   - Databases: change data capture (Debezium, or AWS DMS), or an `updated_at` watermark where CDC is not allowed.
   - Local files and shares: a small agent that syncs to an S3 landing bucket.
   - Every connector emits the same envelope: source URI, version (ETag), modified time, content hash, MIME type, and the access-control principals.
2. **Parse by type.** PDF, Office files and images go through [Docling](https://arxiv.org/html/2501.17887v1) (MIT licence: layout, reading order, tables, OCR). Excel and CSV are **tables, not text**: infer the schema and load them as datasets with column profiles. Emails keep their thread structure.
3. **De-duplicate at three levels.**
   - *Exact:* SHA-256 of normalised bytes. One content object, many locations; each location keeps its own permissions, and a user sees the content if they can see any location.
   - *Near-duplicate:* MinHash LSH on text shingles (Jaccard of at least 0.85) for documents; embedding similarity of at least 0.97 for chunks. Near-duplicates are **linked, never deleted**: results collapse when shown, each copy keeps its own permissions, and a user sees a document if they can see any copy. Chunks whose numbers or dates differ are never collapsed, because embeddings barely move when "30 days" becomes "60 days" (the measurement below shows this). The canonical copy is picked by status (signed, approved), not by the newest timestamp.
   - *Records:* the same supplier in the ERP and in an Excel tracker is resolved with probabilistic matching (for example Splink, with blocking), producing a golden record plus a crosswalk.
4. **Ontology and semantic layer.** Object types, links and per-property provenance, exactly as in section 4. Extracted entities are validated against ontology keys before linking. Business metrics ("value of invoices on hold") are defined once as SQL views.
5. **Indexes, starting in one Postgres.**
   - SQL over the ontology: exact answers, totals, counts.
   - Keyword (BM25 through Postgres full-text or `pg_search`): invoice numbers, codes and names, which vectors handle badly.
   - Vectors: pgvector HNSW with [iterative index scans](https://www.postgresql.org/about/news/pgvector-0.8.0-released-2952/) (0.8+), so filtered searches still return enough results. Real access lists overlap (a document has many principals, a user is in many nested groups), so filter on an array of permission principals with a GIN index and iterative scans, and partition only by tenant or sensitivity tier. Shrink vectors with halfvec (half the size) or binary quantisation plus re-rank; pgvector has no int8 type. Move to Qdrant or OpenSearch only past roughly 50 million vectors.
   - Graph hops through ontology links, using recursive SQL.
6. **Query layer.** A router classifies each question: lookup by ID, structured (text-to-SQL over whitelisted views only), relationship (graph hop), unstructured (hybrid retrieval) or composite (split into parts).
   - Hybrid retrieval: permission pre-filter, then BM25 and vector in parallel, reciprocal-rank fusion, a cross-encoder rerank of the top 50, and collapse by canonical document. Answers carry citations.
   - Caches: exact-question cache keyed by the user's permission scope and the data version; semantic cache for rephrased repeats, keyed by permission scope and data version, and only for questions without entity or parameter values ("on hold for V0042" and "for V0043" embed almost identically); precomputed answers for the most frequent questions; embeddings cached by content hash.
7. **Agent interface.** An MCP server exposing typed tools (`search_documents`, `get_object`, `query_metric`, `traverse`, `list_sources`). Identity comes from the authenticated MCP session (OAuth, then an on-behalf-of exchange), never from a tool argument the model could change. Postgres row-level security enforces it: user context is set per transaction with SET LOCAL, and every view is created WITH (security\_invoker = true), so text-to-SQL cannot bypass it. Permission changes sync within 15 minutes; a revoked permission or deleted source purges its chunks, embeddings and cached answers. CI includes attempts to read across users.
8. **Governance.** Permissions mirrored from Entra ID; PII detection and redaction; every agent query audited; data kept in India (Mumbai, plus Hyderabad for Bedrock's India profile) where client policy requires it. India's DPDP Act restricts transfers to countries on a notified list rather than requiring local storage, so residency is a client decision.

### Measured: the bottleneck, then the impact

This benchmark runs on synthetic, seeded data in a 2-core cloud sandbox, one core per query, using FAISS in-process. pgvector adds planning, permission filtering and a network hop, so its absolute numbers will be higher. The corpus has 250,000 unique documents, 30% exact and 15% near duplicates, and 2,000 "hard negatives" (distinct documents that differ from another by one fact): 364,500 chunks in all. Each row adds one change to the row above. Quality is measured against an exact search of the de-duplicated documents the user may see.

| Step | p50 | p95 | Distinct documents in top 10 | Correct documents in top 10 | Index size |
| --- | --- | --- | --- | --- | --- |
| A. Exact scan of every chunk, permission filter after | 52.1 ms | 54.9 ms | 8.88 | 88.2% | 560 MB |
| B. + approximate index (HNSW) | 0.22 ms | 0.33 ms | 8.88 | 88.1% | 659 MB |
| C. + de-duplicate at ingest | 0.27 ms | 0.38 ms | 9.97 | 99.7% | 453 MB |
| D. + filter first (index per permission group) | 0.22 ms | 0.39 ms | 10.0 | 100% | 453 MB |
| E. + int8 quantisation | 0.14 ms | 0.23 ms | 10.0 | 98.6% | 165 MB |

- **The index removes the scan cost; it does not fix quality.** Step B is about 235 times faster than A but returns the same duplicate-crowded results. De-duplication (C) is what lifts correct documents from 88% to nearly 100%.
- **Filtering after the search starves results when permissions are narrow.** With each user able to see 1 of 64 groups, an exact scan filtered afterwards returned 3.1 results on average (399 of 400 queries came back short of 10), and HNSW filtered afterwards returned 0.7. Filtering first returned 10 every time, in 0.48 ms. The partitions here are disjoint; real access lists overlap, which is why the design filters on principal arrays with iterative scans.
- **Embedding-threshold de-duplication merges documents that differ by one fact.** At a 0.97 threshold it caught 99.1% of planted near-duplicates (31.3% fewer chunks), but it also merged 1,982 of the 2,000 hard negatives. That is why near-duplicates are linked, never deleted, and chunks whose numbers differ are never collapsed.
- **Structured question** ("total value of invoices on hold for vendor V0042", 2 million rows): SQL returned the exact €530,137.83 over 58 invoices in 35 ms on one thread.

Two further figures are arithmetic, not measurements. A top-10 retrieval can see at most 10 of those 58 invoices (17%), so any total it reports is wrong. And if 2% of unique content changes between syncs, hash-aware ingestion embeds about 5,000 chunks instead of 364,500, about 72 times fewer.

The chart below shows why scanning fails as data grows: exact-scan latency rises with corpus size while HNSW stays flat.

&#91;embedded content: kl\_bench/benchmark.py, seed 7 · 200 queries per size, 2-core sandbox, 30 Nov 2026\]

The benchmark is reproducible (`kl_bench/benchmark.py`, seed 7): counts and values repeat exactly, while latencies vary with machine and load. When the synthetic enterprise data arrives, the same harness becomes the service: run the naive pipeline first, then switch on one optimisation at a time and report latency, cost and answer quality at each step. It also needs an end-to-end latency budget (parsing, embedding, reranking and the LLM call), which this test does not measure.

## 12. Hosting on AWS, and where Palantir fits

Host in ap-south-1 (Mumbai). For a cohort, run ERPNext on one non-burstable EC2 `m7i.xlarge` (about $155 a month) and let learners run their own control-tower stacks on their laptops. The $200 new-account credit covers the 6-week reference build on the free plan (an `m7i-flex.large` left on around the clock is roughly $100 of compute over 6 weeks, an estimate to check in the AWS calculator), but not a course run, so the course needs its own budget line. The account must be opened by you: it needs your identity, phone number and payment card, so it cannot be created on your behalf.

### AWS account facts that change the plan

- **Credits:** accounts created since 15 July 2025 get $100 at sign-up plus $20 each for five starter activities (EC2, RDS, Lambda, a Bedrock prompt, a Budgets alert), up to [$200 in total](https://aws.amazon.com/blogs/aws/aws-free-tier-update-new-customers-can-get-started-and-explore-aws-with-up-to-200-in-credits).
- **The free plan ends after 6 months or when credits run out.** The account is then suspended, and closed with its data deleted if not upgraded within 90 days ([FAQ](https://aws.amazon.com/free/faqs/)). Credits on the paid plan last up to 12 months.
- **Free-plan EC2 is limited** to micro and small types plus `m7i-flex.large` and `c7i-flex.large` ([EC2 docs](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.md)). ERPNext needs at least 2 vCPU and 4 GB, and a cohort of learner sites needs about 16 GB.
- **Decision:** start on the free plan for the reference build (`m7i-flex.large`, 8 GB, fits one ERPNext site plus the app). Move to the paid plan, with Budgets alerts at 50%, 80% and 100%, before learners arrive.

### Cohort topology and cost

| Component | Choice | Monthly cost (Mumbai) |
| --- | --- | --- |
| ERPNext, one site per learner, cohort of up to 30 | EC2 `m7i.xlarge`: 4 vCPU, 16 GiB, not burstable; Docker Compose; MariaDB 11.8 | About $155 at [$0.2121/hour](https://aws-pricing.com/m7i.xlarge.html), plus storage |
| ERPNext for a pilot of up to 10 learners | Lightsail 16 GB, 4 vCPU (burstable), 320 GB SSD | [$84](https://aws.amazon.com/lightsail/pricing/) |
| Learners' control-tower stacks | Their own laptops: Docker Compose, 8 GB RAM or more | $0 |
| Reference deployment for demos | Lightsail 8 GB, 2 vCPU, 160 GB SSD | [$44](https://aws.amazon.com/lightsail/pricing/) |
| Raw data, base and golden snapshots, nightly backups | S3, plus a copy outside the account | Small at about 10 GB |
| API keys and secrets | SSM Parameter Store (standard parameters) | No charge |
| Assistant | Bedrock, India geographic profile | Usage-based; capped by Budgets alerts |
| Monitoring | CloudWatch alarms on CPU, memory and disk; an external uptime check | Small |

- **Why EC2 for the cohort, not Lightsail:** Lightsail bundles run on burstable CPU, and 30 learners loading or resetting at once would drain the CPU credits. Load-test 30 concurrent sites on the chosen host before the cohort, and move up to `m7i.2xlarge` if pages get slow.
- **Learner runtime:** each learner runs Postgres, the API, workers and the web app locally from the starter repository's Docker Compose file, against their own cloud ERPNext site over HTTPS. Laptops sit behind NAT, so learners sync by polling; webhooks are shown in the reference deployment.
- **Learner isolation:** one bench, many sites. Each learner gets a subdomain routed by Host header, their own ERPNext user, and a reset command that restores the clean base backup and rotates that site's keys (section 5). Restores lock per site, so resets run in parallel.
- **Operations:** nightly backups of every site to S3 plus a copy outside the account; a restore runbook rehearsed before the cohort; alarms that page the trainer.
- **Production path:** move Postgres to RDS or Aurora (pgvector 0.8 is [supported](https://aws.amazon.com/about-aws/whats-new/2024/11/amazon-rds-for-postgresql-pgvector-080)) and the app to ECS Fargate, managed in Terraform. Not needed for the course.
- **Confirm on your account on day 1:** a Claude call through Bedrock's India profile (section 9).

### Palantir: an optional module, not the platform

Palantir's free Developer Tier is real and includes the generally available apps (Ontology, Workshop, Pipeline Builder, AIP Logic). Its limits are not published; users on Palantir's forum report about [5 users per instance](https://community.palantir.com/t/why-can-i-only-add-up-to-5-users-in-palantir-foundry/3911), [60 action types](https://community.palantir.com/t/foundry-limits-me-to-max-60-action-types/6699/2), [caps on link types](https://community.palantir.com/t/too-many-link-types-in-ontology/6948), and [sign-up from India](https://community.palantir.com/t/palantir-availability-from-india/3672). Those reports rule it out as shared infrastructure. Palantir has [not stated publicly](https://community.palantir.com/t/academic-use-of-foundry-for-university-paper/6303) whether teaching use is allowed: read the Terms of Service before using it with a cohort.

Recommendation: keep the system of record open (Postgres, Python, Zen JSON). Add one optional week in which each learner rebuilds their ontology in their own Developer Tier account. The concepts map one to one: Object Type to `ont` table, Link Type to link table, Action Type to the action service, AIP Logic to the assistant. Learners keep skills they can use anywhere, and the course has no dependency on a vendor's free tier.

## 13. Decisions (ADRs)

The four open decisions, plus one the brief did not list, each with what was rejected and why.

| # | Decision | Recommendation | Rejected, and why | Consequences |
| --- | --- | --- | --- | --- |
| ADR-1 | Where the shared ERPNext runs | ERPNext v16.61.x on MariaDB 11.8, one bench in Mumbai with **one site per learner**: EC2 `m7i.xlarge` for a cohort, Lightsail 16 GB for a pilot of up to 10. Sites reset to a clean base backup, with keys rotated per site after every restore | *One shared site:* learners' holds and approvals collide and the answer key stops matching. *ERPNext on each laptop:* 4 GB+ per learner and a day of setup; kept as the offline fallback. *Lightsail for 30 learners:* burstable CPU. *Postgres for ERPNext:* [not supported in v16](https://discuss.frappe.io/t/is-erpnext-officially-supported-with-postgresql/163329) | About $155 a month for a cohort; resets take minutes; MariaDB for ERPNext alongside Postgres for the ontology |
| ADR-2 | How much BPI data to load | **All of it into the ontology; about 1,500 whole POs (about 5,000 items) from `companyID_0000` into ERPNext**, plus an open live window. Learners project the trainer's fixed sample manifest into their own site; the trainer's golden reference with the hidden set is used for marking | *Everything into ERPNext:* v16 rejects invoices dated before their PO, needs fiscal years back to 1948, and queues revaluation jobs; snapshots and restores become slow. *"One company, one year":* that is still about 99% of the data. *Partial POs:* break PO totals | Rules run on the full history; actions run on the ERPNext sample; the planted cases are always inside the sample |
| ADR-3 | Rules engine | **GoRules Zen 2.1.x** (MIT, `pip install`, JSON rules diffable in git, embeddable MIT editor). Features computed in SQL | *Drools 10.2:* needs a Java, Maven and Quarkus service; Apache KIE is [still incubating](https://kie.apache.org/blog/kie_10_2_0_release); heavy for a Python course. Its Rete engine handles cross-record joins natively, but SQL does that here | Set-based rules live in SQL views; Zen function nodes are JavaScript only; use Debian-based images |
| ADR-4 | Which course weeks | **A 6-week block in the second half** of the programme, after modules on SQL, Python APIs and LLM tool use, done in **teams of 3–4**. Week plan in section 14 | *Earlier:* learners would fight the tooling instead of the problem. *Solo learners:* the full build is about 6 weeks for one experienced engineer | Course length is not in the brief: confirm the programme's total weeks to fix exact dates |
| ADR-5 | Licence of the course repository (not in the brief) | **AGPL-3.0** for the starter repo; CC BY 4.0 credits for data | *MIT:* MIT code may import [pm4py](https://pypi.org/project/pm4py/) (AGPL-3.0), but anything distributed together with it falls under the AGPL anyway, so declaring AGPL keeps it simple. The loader module runs inside Frappe and imports ERPNext's GPL-3.0 mappers, which is compatible with AGPL-3.0 | Learners may publish their work openly; closed commercial reuse needs pm4py and the loader module replaced or relicensed |

## 14. Delivery plan, packaging and marking

The reference build realistically takes **6 weeks for one engineer**, not 3–4. The brief's estimate leaves out the synthetic layer (section 2), the ERPNext v16 workarounds (section 5) and packaging (step 9). The knowledge-layer service adds about 2 weeks once its data arrives, and can run in parallel with a second engineer.

### Reference build

&#91;embedded content: Reference build · 6 weeks, 5 gates\]

Each gate is a demo, not a status update. Logic starts in week 3 on the full ontology while the ERPNext projection finishes; nothing after week 3 can start until the golden snapshot exists.

### Learner milestones (6-week block)

| Week | Teams build (starter repo provides the rest) | Evidence handed in |
| --- | --- | --- |
| 1 | Their ERPNext site and API key; raw data landed with the provided land and stage scripts; a profile of the data | A data-quality report that finds the 1948 dates, tied timestamps and value mismatches |
| 2 | Ontology schema, keys, provenance catalog, loader into Postgres | Re-running the loader changes nothing; every column has a catalog row |
| 3 | Run the provided ERPNext projection on the trainer's sample manifest; polling sync and reconciliation | A change made in ERPNext shows in the ontology within 5 minutes |
| 4 | Seven decision tables (R1–R6 and DQ1) with tests, supplier risk score, deviation checks, replay clock | Planted-error recall and control false positives on the public set |
| 5 | Five actions with permission, pre-check, audit and undo, inside the provided workbench shell | A demo of hold, release and undo, with the audit trail |
| 6 | Assistant with evaluation set; final proof run and miss log | Evaluation report, miss log, 10-minute demo |

The starter repository provides the Docker setup, the land and stage scripts, the ERPNext projection script, and the workbench shell with its page layouts. Teams build the ontology, rules, actions and assistant. The late-delivery model is a stretch goal in week 4.

### Starter repository

`docker/` (ERPNext, Postgres, app), `loader/` (land, stage, synthesize, plant, build, project), `ontology/` (migrations, catalog), `features/` (SQL), `rules/` (Zen JSON with fixtures), `models/`, `actions/`, `api/` (FastAPI), `web/` (React), `assistant/` (tools, prompts, evaluations), `eval/` (public planted cases) and `docs/` (brief, milestones, marking, `DATA_CREDITS.md`). The answer key and a **second, hidden set of planted errors** live in a private trainer repository, so learners cannot tune rules to the public cases.

### Marking scheme (100 points)

| Area | Points | What earns them |
| --- | --- | --- |
| Rules and models | 20 | Recall on the hidden planted set; false positives on controls; tests; explanations |
| Data and loader | 15 | Idempotent; dirt flagged, not fixed; provenance complete |
| Ontology design | 15 | Keys, links, provenance classes, the extra objects |
| Actions | 15 | Permission, pre-check, audit and undo on every action |
| Assistant | 15 | Evaluation pass rate; no unsafe proposals on adversarial cases |
| Engineering quality | 10 | Runs from a clean clone with one command; CI green; README |
| Workbench | 10 | An analyst can triage and act without reading the code |

**Gate:** any write the team's action service makes to ERPNext without an audit record caps the grade at 50, whatever else is done.

## 15. Risk register

The top three risks are real company names next to fake misconduct, an alert flood, and the AWS free plan deleting the environment mid-course. All three have mitigations designed in above.

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Real GLEIF companies and real Enron people appear next to planted fraud flags | High | High | Synthetic LEIs and names (real LEIs are public and re-identify a pseudonym); disclaimer in the UI and course pack; no Enron names in exceptions |
| Learners reuse API keys or passwords across sites on the shared bench | Medium | High | Rotate encryption key, API keys and admin password per site after every restore; no System Manager role for learners; server scripts disabled |
| Exception flood makes the inbox useless | High | High | Redefined R2; grouping per PO; priority ranking; replay clock |
| AWS free plan suspends at 6 months or when credits run out, then deletes data | Medium | High | Upgrade to the paid plan before the cohort; Budgets alerts; keep snapshots outside the account too |
| Models learn the synthetic generator instead of real behaviour | Medium | Medium | Predict real lead time; tag synthetic values; document the generator |
| ERPNext v16 validations block the loader | High | Medium | Whole-PO sample plus projection rules (section 5); load test in CI |
| ERPNext minor updates change API behaviour | Medium | Medium | Pin the image tag; contract tests for all 5 actions |
| 30 learners load or reset at once and overload the shared host | Medium | Medium | Non-burstable EC2 host; load test of 30 sites before the cohort; staggered load slots |
| Prompt injection in a supplier email leads to a harmful proposal | Medium | High | No write tools; server-side validation; adversarial evaluation slice |
| Bedrock's India profile is unavailable on a new-plan account | Medium | Medium | Test on day 1; Claude API as the fallback behind the same interface |
| Licences of course data are unclear (original BPI terms, the OCEL conversion) or breached (pm4py AGPL) | Medium | Medium | Confirm each licence before publishing; `DATA_CREDITS.md`; AGPL repository |
| Client security refuses `Sites.FullControl.All` for SharePoint permission scans | Medium | Medium | Raise in week 1; fall back to per-site access (`Sites.Selected`) and delegated permissions |
| Answer key leaks between cohorts or through provenance queries | Low | Medium | Trainer-only planting; per-value provenance kept out of learner data; hidden set rotated per cohort |
| Tied timestamps make rule results change between runs | High | Low | Stable ordering by event id; determinism test in CI |

## 16. Sources and data credits

### Data credits (copy into `DATA_CREDITS.md` and course material)

| Source | Credit | Licence |
| --- | --- | --- |
| [BPI Challenge 2019](https://research.tue.nl/en/datasets/bpi-challenge-2019/) | B.F. van Dongen, 4TU.ResearchData, doi:10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1 | Confirm on the 4TU page |
| [BPI Challenge 2019 (OCEL)](https://data.4tu.nl/datasets/46a7e15b-10c7-4ab2-988d-ee67d8ea515a/1) | Khayatbashi, Hartig, Jalali, doi:10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1 | Not stated: confirm |
| [Event graph of BPI Challenge 2019](https://research.tue.nl/en/datasets/event-graph-of-bpi-challenge-2019/) | D. Fahland, S. Esser, doi:10.4121/14169614.v1 | CC BY 4.0 |
| [Simulated OCELs: O2C, P2P, hiring, hospital](https://zenodo.org/records/13879980) | A. Berti, Zenodo 13879980 | CC BY 4.0 |
| [Collection of 7 OCELs](https://zenodo.org/records/18333978) | A. Berti, Zenodo 18333978 | CC BY 4.0 |
| [Enron emails as OCEL](https://zenodo.org/records/18334093) | A. Berti, Zenodo 18334093 | CC BY 4.0 |
| [P2P OCEL 2.0](https://zenodo.org/records/8412920) | G. Park, L. Tacke genannt Unterberg, Zenodo 8412920 | CC BY 4.0 |
| [GLEIF Golden Copy](https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy) | Global Legal Entity Identifier Foundation | [CC0](https://gleif.org/en/about/open-data) |
| [ERPNext](https://github.com/frappe/erpnext) | Frappe Technologies | GPL-3.0 |

### Technical sources

- BPI 2019 statistics and challenge questions: [ICPM 2019 challenge page](https://icpmconference.org/2019/?p=302); flow counts from [submission 7](https://icpmconference.org/wp-content/uploads/BPI-Challenge-Submission-7.pdf); attributes from [submission 2](https://icpmconference.org/wp-content/uploads/BPI-Challenge-Submission-2.pdf); missing invoice numbers from [submission 3](https://icpmconference.org/wp-content/uploads/BPI-Challenge-Submission-3.pdf); missing quantities from the [CKM report](<https://ckmnet-website-blog.s3.amazonaws.com/CKM_BPI_Challenge2019_FINAL+(SUBMIT).pdf>); vendor and timestamp counts from [Adeleet/BPIC2019](https://github.com/Adeleet/BPIC2019).
- GLEIF counts: [Golden Copy API, latest publish](https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest); field values: [GLEIF data dictionary v1.2](https://www.gleif.org/lei-data/access-and-use-lei-data/gleif-data-dictionary/2025-11-18_gleif-data-dictionary_v1.2_final.pdf).
- ERPNext v16 behaviour, read from source on 30 Nov 2026: [buying\_controller.py](https://github.com/frappe/erpnext/blob/version-16/erpnext/controllers/buying_controller.py), [purchase\_invoice.py](https://github.com/frappe/erpnext/blob/version-16/erpnext/accounts/doctype/purchase_invoice/purchase_invoice.py), [purchase\_order.py](https://github.com/frappe/erpnext/blob/version-16/erpnext/buying/doctype/purchase_order/purchase_order.py), [workflow.py](https://github.com/frappe/frappe/blob/version-16/frappe/model/workflow.py), [frappe\_docker](https://github.com/frappe/frappe_docker), [REST API docs](https://docs.frappe.io/framework/user/en/api/rest), [v16 release](https://frappe.io/blog/engineering/announcing-version-16).
- Rules and process mining: [GoRules Zen](https://github.com/gorules/zen), [Zen decision tables](https://docs.gorules.io/learn/authoring/decision-tables), [Apache KIE 10.2](https://kie.apache.org/blog/kie_10_2_0_release), [pm4py on PyPI](https://pypi.org/project/pm4py/), [token replay vs alignments on BPIC 2019](https://arxiv.org/pdf/2007.14237).
- Knowledge layer: [pgvector 0.8.0](https://www.postgresql.org/about/news/pgvector-0.8.0-released-2952/), [Graph driveItem delta](https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0), [OneDrive scan guidance](https://learn.microsoft.com/onedrive/developer/rest-api/concepts/scan-guidance), [Docling](https://arxiv.org/html/2501.17887v1), [Qdrant quantization](https://qdrant.tech/documentation/manage-data/quantization/).
- AWS and Palantir: [Bedrock India geographic inference for Claude](https://aws.amazon.com/blogs/machine-learning/amazon-bedrock-expands-claude-model-availability-to-india-cross-region-inference/), [AWS free tier update](https://aws.amazon.com/blogs/aws/aws-free-tier-update-new-customers-can-get-started-and-explore-aws-with-up-to-200-in-credits), [free tier FAQ](https://aws.amazon.com/free/faqs/), [free-plan services](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.md), [Lightsail pricing](https://aws.amazon.com/lightsail/pricing/), [Palantir community: developer tier](https://community.palantir.com/t/developer-tier-billing-usage/5684).
