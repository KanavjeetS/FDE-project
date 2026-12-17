# Expected values for the scratch fixture (ont_logic.sql)

Copied from docs/phases/PHASE_4_PLAN.md section 8.2 and 8.3. The live tests parse the table
below; the plan is the source. Anything not listed must not fire.

## 8.2 Items and the expected exception set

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

## 8.3 Expected Declare violations at end

D2: R2-A, R2-B, R2-C. D6: R7-D. Nothing else (BPI items only).
