# Original project brief (as received, 2 Dec 2026)

This is the brief exactly as the project owner gave it. **It is not the source of truth.**
`docs/DESIGN.md` reviewed this brief, corrected 16 points in it (DESIGN §1), and settled
its open decisions (DESIGN §13, `docs/DECISIONS.md`). Where this brief and DESIGN.md
differ, build what DESIGN.md says. The table at the end shows where each point of the
brief was resolved.

---

## FDE project: Procure-to-pay control tower — what needs to be built (summary)

**GOAL**
One working system: many sources feed one ontology, rules and models flag problems, and the
user's decision is written back to the ERP.

**WHAT WE ALREADY HAVE (downloaded)**
Real purchase-order history (BPI Challenge 2019: purchase orders, line items, vendors, staff),
simulated procure-to-pay and order-to-cash event logs, GLEIF company and ownership records,
Enron emails, ERPNext and OFBiz source code.

**STEPS**

1. Stand up ERPNext on Docker, one shared instance for the cohort. Create the demo company, switch on Buying, Stock and Accounts, create API keys.
2. Build the loader (the biggest job). Put one consistent story into ERPNext: suppliers, items, purchase orders, goods receipts, invoices and payments taken from the BPI 2019 data. Vendors in that data are anonymised codes, so give each one a company from GLEIF and label that link as assigned for teaching. Keep the event logs as the record of what actually happened. Leave the real dirt in (some events are dated 1948): finding it is part of the exercise.
3. Design the ontology. Objects: Supplier, Legal Entity (GLEIF), Purchase Requisition, Purchase Order, PO Item, Goods Receipt, Invoice, Payment, Material, Employee, Email. Define the links, one key per object, and for every property the source it came from. Store it in Postgres.
4. Write the logic.
   - Rules, kept as decision tables in a rules engine: three-way match of purchase order, goods receipt and invoice; invoice before goods receipt; duplicate invoice; purchase order raised after the invoice; approval limit crossed; price changed after approval.
   - Scores and models: supplier risk score (late deliveries, mismatch rate, ownership from GLEIF); late-delivery prediction; cases that skip the standard process path.
5. Build the actions, written back to ERPNext through its API: hold an invoice, release it, raise or approve a purchase order, open a query to the supplier. Each action needs: who may do it, a check before it runs, an audit record, and a way to undo it.
6. Build the workbench: an inbox of exceptions, a page per supplier and per purchase order, and the action buttons.
7. Add the AI assistant: for one exception it gathers the facts from the ontology, drafts the supplier email and proposes an action; a person approves. Test it on a fixed set of cases.
8. Prove it works: plant about 20 known errors, show which rules catch them, and record the misses.
9. Package it for learners: starter repository, Docker setup, project brief, week-by-week milestones, marking scheme, trainer's answer key. Credit every data source.

**DECISIONS NEEDED**

- Where the shared ERPNext runs.
- How much of the BPI data to load: all of it, or one company and one year.
- Rules engine: GoRules Zen or Drools.
- Which weeks of the course this project takes.

**ROUGH EFFORT (estimate)**
Three to four weeks for one person to build steps 1 to 8 as the reference version; the loader
in step 2 is one to two weeks of that.

## Data and systems (all open, free to download)

1. Simulated event logs: order-to-cash, procure-to-pay, hiring, hospital (CC BY 4.0) — https://zenodo.org/records/13879980
2. Collection of 7 object-centric event logs (CC BY 4.0) — https://zenodo.org/records/18333978
3. Enron emails as an event log: 10,000 / 100,000 / all mails (CC BY 4.0) — https://zenodo.org/records/18334093
4. BPI Challenge 2019, real purchase orders, event-log version (CC BY 4.0) — https://doi.org/10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1
5. BPI Challenge 2019, graph version (CC BY 4.0) — https://doi.org/10.4121/14169614.v1
6. GLEIF company records, ownership links, reporting exceptions — take the CSV files (CC0) — https://www.gleif.org/en/lei-data/gleif-golden-copy/download-the-golden-copy
7. ERPNext, the live system we write back to (GPL-3.0) — https://github.com/frappe/erpnext
8. Apache OFBiz, the alternative (Apache-2.0) — https://github.com/apache/ofbiz-framework

Total size: about 1.4 GB. Give credit to each source when the data is used in course material.

## Knowledge-layer requirement (follow-up from the project owner)

> If you have an enterprise system which has data segregated on different sources sharepoint,
> databases, s3 drive and local files as well. how you will build a knowledge layer which agent
> can talk to and also should be optimized in such a way that queries are answered quickly as
> huge data will take long for embeddings to filter for similarity and top search. at the same
> time, there might be data redundancy, handle that too. think of it and share your points,
> methodology, architecture and the solution.
>
> Excellent approach Kanav, try to build a service for this which will connect these different
> sources and will showcase the bottleneck first and than the impact of our solution. I will
> share the complete requirement with some synthetic data. meanwhile you try to build this
> architecture and where to host this (also we will be deploying this on AWS, so build an
> account as well, you get $200 for free when you create the account).
> Data sources has to be segregated in all forms and at all possible sources: Sharepoint,
> cloud, db, excel, csv, images, pdf. And data needs to be structured in sementical and in
> ontological way and queries on that needs to be very quick. Palantir did created major this,
> one layer for all agents to talk with. Which can answer all the complex problems of an
> enterprise like one hive mind. And than follow the steps to first create one ontology layer.
> You can use Palantir, it's free for learners.

---

## Where each point of the brief was resolved

| Brief says | Resolved as | Where |
| --- | --- | --- |
| One shared ERPNext instance for the cohort | One bench, **one site per learner**, reset to a clean base with keys rotated | DESIGN §1 #4, ADR-1 |
| Load all BPI, or one company and one year | **All of BPI into the ontology** (Postgres `ont`); about 1,500 whole POs plus a live window into ERPNext | ADR-2, ADR-6 |
| GoRules Zen or Drools | **GoRules Zen 2.1.x**, with set-based features in SQL | ADR-3 |
| Which course weeks; 3–4 weeks of effort | **6-week block**, teams of 3–4; reference build about 6 weeks | ADR-4, DESIGN §14 |
| Give each vendor a company from GLEIF | **Synthetic** legal entities copying GLEIF structure, with valid ISO 17442 check digits, tagged `assigned_for_teaching` (real LEIs would re-identify) | DESIGN §1 #8, §5 |
| 11 object types | **15**: adds Process Event, Exception, Action, Audit Record; System Actor separated from Employee | DESIGN §1 #11, §4 |
| Rule "invoice before goods receipt" | Redefined as R2 **"paid or unblocked before receipt"** (the original is the normal flow for about 88% of items) | DESIGN §1 #2, §6 |
| Plant about 20 errors | **24 planted + 20 near-miss controls**, plus a hidden marking set | DESIGN §1 #10, §10 |
| Data item 4 is "BPI 2019, event-log version" | That DOI is the **2023 OCEL conversion**; the original XES log is also used as the primary history | DESIGN §1 #5, §2 |
| Enron emails as the Email object | Structure and retrieval noise only; supplier threads are **generated** and labelled synthetic | DESIGN §1 #9 |
| OFBiz as the alternative | **Dropped**: immature REST API and about 50 CVEs, including pre-auth RCE before 24.09.08 | DESIGN §1 #16 |
| ERPNext source code | Not downloaded as source: run **ERPNext v16.61.x** from frappe_docker images | CLAUDE.md, Phase 0 |
| Build an AWS account; $200 free credits | The account must be opened by the owner (identity, phone, card). Free plan for the reference build, paid plan with Budgets before any cohort | DESIGN §1 #15, §12; `docs/YOU_PROVIDE.md` |
| Use Palantir as the platform | Open stack (Postgres + **open-foundry** + Zen); Palantir is an optional one-week module | DESIGN §12 |
| Knowledge layer, "one hive mind" | Ontology-first knowledge layer with permission-aware retrieval, linked (never deleted) de-duplication, routing to SQL/graph/hybrid, one MCP server; the bottleneck is shown first, then each fix | DESIGN §11, Phase 8 |
| Sources: SharePoint, cloud, DB, Excel, CSV, images, PDF | `dataplane/` connectors, one envelope | BUILD_PLAN Phase 1 |
