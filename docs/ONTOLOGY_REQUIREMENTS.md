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
