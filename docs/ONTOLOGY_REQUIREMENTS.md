# Ontology requirements: "Procure-to-Pay: building an ontology and using it"

Source: `ONTOLOGY_P2P.docx`, provided by the owner on 11 Dec 2026 with the instruction to follow
everything in it. Data: `data/raw/ocel_sim/02_p2p.xml` (4,493 objects, 8,300 events).
This file records each requirement, how the project meets it, and what is still open.

## 1. Method (document section 2)

| Step | Document | How the project follows it |
|---|---|---|
| 1 | List the nouns the business uses | Object types named in business words: requisition, order, goods receipt, invoice, payment, supplier |
| 2 | Map each noun to its source and ID field | `ont.property` (source system and field per column), `ont.external_id` |
| 3 | Keep the properties people use | Only decision-driving columns in `ont`; the rest stays in `raw` / `stg` |
| 4 | Draw the links; objects in one event are linked | Link types in the pack; the loader derives links from shared events (Phase 3) |
| 5 | Rules and actions in plain words, then code | Decision tables for rules (Phase 4); action manifests (Phase 2) |
| Check | Ask a real business question through it | Section 5 questions become acceptance tests |

## 2. Objects and properties (document section 3)

| Document object | Our type | Property mapping |
|---|---|---|
| Purchase Requisition | PurchaseRequisition | total_amount→totalAmountEur, priority, department; plus status |
| Purchase Order | PurchaseOrder | order_date→orderDate, total_amount→grandTotalEur, status |
| Supplier | Supplier | supplier_name→name, supplier_rating→rating, terms→paymentTerms |
| Goods Receipt | GoodsReceipt | receipt_date→postedAt, condition |
| Invoice | Invoice | invoice_number→supplierInvoiceNo, amount→amountEur, due_date→dueDate |
| Payment | Payment | amount→amountEur, payment_method→paymentMethod, payment_date→clearedAt |
| (every event) user, cost_center | ProcessEvent | PerformedBy→Employee, costCenter |

The simulated log has no currency; its amounts are loaded into the EUR columns as-is (assumption).

## 3. Links

| Document link | Our link |
|---|---|
| Requisition becomes Order | RequisitionBecomes (many requisitions to one order: 448 orders batch 2+) |
| Order sent to Supplier | OrderedFrom |
| Goods Receipt / Invoice three-way match | ReceiptFor and InvoiceFor, through PoItem |
| Invoice settled by Payment | Pays |

Our model is item-level (PoItem) because the main dataset (BPI 2019) is. The simulated log is
order-level, so its loader creates one derived item per order.

## 4. Actions and rules

The document's actions (Create/Approve/Reject PR, Create/Approve/Send PO, Receive Goods, Receive
Invoice, Three-way Match, Make Payment) are the events in the data. They are kept as
`ProcessEvent` history with who, when and cost centre. The actions a user can *perform* in the
control tower remain HoldInvoice, ReleaseInvoice, RaisePurchaseOrder, ApprovePurchaseOrder and
OpenSupplierQuery. Phase 5 executes all five through `actions/` (ADR-20), the only write path to
ERPNext, with an audit record for every write (Gate 5, measured 19 Dec 2026).

| Document rule | Our rule | Status |
|---|---|---|
| 1. An order needs an approved requisition | R7 (new) | Enum in Phase 2; logic done in Phase 4 (ADR-19 L23) |
| 2. Three-way match, ±1 for rounding | R1 | **Decided:** the owner chose ±1 (ADR-17 item 1). Phase 4 uses €1.00 absolute from `packs/p2p/settings.json` (ADR-19 L1). The kit's "2% or €50" (DESIGN.md §6) is superseded |
| 3. Missing goods or differing amounts put the invoice on HOLD | R1 result + HoldInvoice | Logic done in Phase 4 (R1 fires `MISSING_GOODS` or `GAP`). HoldInvoice is executed through `actions/` in Phase 5 (ADR-20; G5.1 hold, release and undo round trip on one real invoice; ADR-19 L21 stored the recommendation) |
| 4. Pay before due_date | R8 (new) | Enum in Phase 2; logic done in Phase 4 (ADR-19); planted cases 3 of 3 |

## 5. Exercises: answers the model must reproduce

Computed on 11 Dec 2026 directly from the XML. The document's own code reproduces its stated
output: 870 orders, 803 OK, 67 HOLD; PO3411 is OK and its supplier is Supplier14.

1. **77 mismatch events vs 67 held orders.** The 77 events are on 77 different orders, and only 8
   of those are among the 67. 69 logged mismatches have amounts that agree, and 59 held orders
   were never logged as mismatches. All 67 holds trace to a data defect: 30 held orders carry two
   invoices, and 41 invoice IDs are reused across orders (44 held orders touch one); every held
   order has at least one of the two. The log's mismatch events are therefore not derived from
   the amounts. All 67 held orders were paid anyway.
2. **Invoices paid after due date: none.** All 900 payment links are 16 to 33 days early.
   Rule R8 is still needed; its tests must use planted late payments.
3. **Hold Invoice record.** It lives as an `Action` object linked to the invoice (ActsOnInvoice),
   with requester, approver, `reason`, and an audit record (Records).
   **Phase 5 status:** the hold is written as an action with a hash-chained audit record
   (G5.1, G5.3, ADR-20). The link types `ActsOnInvoice` and `Records` are in `packs/p2p`. Whether
   the Action object carries the requester and approver fields the document asks for was not
   checked in Gate 5.
4. **Is the supplier rating telling the truth?** Barely. Share of orders held: A 9.0% (20/223),
   B 11.1% (43/388), C 11.8% (34/289). The ranking is in the expected order but the gap is small,
   and the holds come from the defect in exercise 1, so the rating should not be judged on this.
5. **What BPI 2019 changes.** Orders gain items (`PoItem`), and matching depends on the flow type
   (`FlowType`: three-way, two-way, consignment). The model already has both.

## 6. Loader requirements for the simulated log (Phase 3)

- Reused invoice IDs: key invoices per (invoice ID, order) and raise a data-quality exception
  (DQ1), so the many-to-one `InvoiceFor` link holds and the 67-hold result is unchanged.
- Derive one `PoItem` per order.
- Acceptance: load the log, then answer exercises 1 to 4 through the ontology with the numbers above.

## 7. Open items

- ~~Three-way match tolerance (rule 2).~~ Closed: ±1, owner decision (ADR-17 item 1); implemented as
  €1.00 absolute (ADR-19 L1).

## 8. Status of Phase 6 to 9 items (19 Dec 2026)

Status words: **built** (code exists and was run or tested as stated), **built, not run** (code
exists; the check that would prove it was not run), **not built**. "See evidence" means the figure
is in a gate artifact and is not repeated here.

| Requirement | Phase | Status | Detail |
|---|---|---|---|
| Ask a business question through the ontology (section 1, Check): exception inbox grouped per PO, supplier page, PO page | 6 | Built; browser verification not run | The API serves them from `ont` (`webapi/API_CONTRACT.md`). G6.3 measured: inbox p95 33.73 ms with 345,296 open exceptions. The browser checks G6.1, G6.2, G6.4 and G6.5 are pending (Chromium system libraries not installed) |
| Rule 3: a mismatch puts the invoice on HOLD, done by a person in the workbench | 6 | Built, not run in a browser | Hold and release go through the action service. The service-level round trip was measured in Gate 5 (G5.1). The workbench path (G6.1, G6.2) is pending |
| Exercise 3: the hold lives as an `Action` object with requester, approver, reason and audit record | 6 | Partly | The workbench shows action state and the audit chain (admin page, API only until G6.1 and G6.5 are run). Whether the `Action` object carries requester and approver fields was still not checked |
| Segregation of duties: requester is not approver; the browser may not name an approver | 6 | Built | The BFF sets the acting user from the session; the action service and the ERPNext guard enforce it (ADR-20, ADR-21) |
| Exercise 4: is the supplier rating telling the truth | 6 | Built, not run in a browser | The supplier page shows the rating, the risk score and band, and the trend. The held-order shares in section 5 are unchanged |
| Rule 2 and 3 advice written for a person (draft hold reason, supplier query) | 7 | Built offline; live evaluation **not run** | The assistant proposes an action with cited facts; a person approves before anything is written. Quality against the planted cases (G7.3 to G7.7) was **NOT RUN**: no credential provided by owner. The offline replay uses fake recordings |
| Numbers in an assistant draft come from the ontology | 7 | Built | The validator rejects any number, date, key or recipient that does not trace to a tool result. Proven offline on scripted cases only |
| Rule 1: an order needs an approved requisition (R7); Rule 4: pay before due date (R8) | 7 | Not gated | The assistant evaluation gates on the kit's 24 planted cases (R1 to R6, DQ, X); R7 and R8 are reported separately. Live results not run |
| Link documents (contracts, correspondence, scorecards) to the supplier, order and invoice objects | 8 | Built on a generated corpus | Ingest links text to `ont` keys that exist; 6,002 locations to 5,890 chunks. No owner dataset exists. The XLSX table was not ingested. Vendor codes and PO numbers in free text are linked at query time, not at ingest |
| Answer "total value of invoices on hold for supplier X" through the ontology (structured questions) | 8 | Built; measured non-zero on dev data | The router sends it to the `invoices_on_hold` metric. Five seeded holds (learner1, 20 Dec 2026) total 13,744.00 EUR across `vendorID_0103`..`0107`; `ont.invoice.on_hold` is 5 after `make reconcile-holds APPLY=yes` (EXCLUDE ACC-PINV-2026-00098). Holds made directly in ERPNext are not read back yet (ADR-25) |
| Permission-aware answers: a user sees only what their principals allow | 8 | Built; cross-user results see evidence | Row security on `kl.*` with a scope hash; MCP audience `ct-kl`. `ont.*` itself has no row security (ADR-23 item 6) |
| Hybrid retrieval with BM25 | 8 | Built, not BM25 | Uses Postgres `ts_rank_cd`, not true BM25 (ADR-23 item 3). Reranker built, off |
| Benchmark of the knowledge layer | 8 | Built; figures see evidence | `make bench` writes `build/kl-bench/report.md` |
| Run the control tower for learners (course pack: starter repo, milestones, marking) | 9 | Built | `make course-pack` builds `build/starter/` without the trainer-only scoring files |
| Hidden-set check of the rules | 9 | Built; counts see evidence | `make proof-hidden` runs in a throwaway copy; no rule is tuned for it |
| Deploy the control tower on AWS | 9 | Not built (written, not deployed) | Terraform for ap-south-1 is written, validated and planned offline. The owner chose not to deploy or spend, so staging and the 30-site AWS load test were **NOT RUN** (ADR-24) |
| Load for a cohort of learners | 9 | Built at reduced scale | A local 5-site load test is the target; the 30-site test is not run. Figures see evidence |
