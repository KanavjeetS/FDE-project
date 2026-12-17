# Phase 3 task 3.1: measurements (data part)

Measured 13 Dec 2026 on branch `phase-3`. Scripts are kept outside the repo in `D:\ClaudeTemp\claude\s\184792371211\scratchpad\`. Counts only: no user, vendor or case values are recorded here.

Method: streaming parsers only. XES via `xml.etree.ElementTree.iterparse` with `clear()` per trace; OCEL via `ijson` (yajl2_c backend, run with `uv run --no-project --with ijson`, no dependency file changed); simulated log via `iterparse`. Peak RSS from `/usr/bin/time -v`.

## 1. BPI 2019 XES (`data/raw/bpi2019/BPI_Challenge_2019.xes`, 728,558,522 bytes)

| Check | Measured | Plan value | Result |
| --- | --- | --- | --- |
| Traces (cases = PO items) | 251,734 | 251,734 (G3.1) | equal |
| Events | 1,595,923 | 1,595,923 (G3.1) | equal |
| Distinct `concept:name` per trace | 251,734 | 251,734 | equal |
| Distinct (Company, Purchasing Document) | 76,349 | 76,349 (G3.1) | equal |
| Distinct Vendor values (trace attr) | 1,975 | 1,961 to 1,975 | upper end of the range |
| Distinct User values (event attr) | 628 (608 non-batch + 20 `batch_*`) | 627 | **differs by 1**, see section 4 |
| Distinct org:resource values | 628, identical set to User (0 events where User differs from org:resource) | n/a | recorded |
| Distinct activities | 42 | n/a | recorded |
| Events before 2018 | 318 (1948: 10, 1993: 9, 2001: 22, 2008: 45, 2015: 3, 2016: 6, 2017: 223) | "the 1948 rows" | **the out-of-range set is wider than the 1948 rows** |
| Events after 2019 | 2 (2020) | n/a | recorded |
| Timestamp min / max | 1948-01-26 / 2020-04-09 | n/a | recorded |
| Event id attribute | none (no `id`, `concept:id` or `event_id` key) | deterministic event id assumed | **assumption fails**: the stager must derive an id (case + position in trace) |
| (case, timestamp, activity) tie groups | 28,676 groups, covering 209,589 events (13% of all events) | n/a | **ties are common**: the ordering key `(timestamp, event_id)` needs the derived id |
| Missing or empty timestamps | 0 | n/a | recorded |

Attribute names and types (scope "event" for event attributes, "trace" for case attributes; null = missing or empty value):

| Scope | Key | Type | Occurrences | Null or empty |
| --- | --- | --- | --- | --- |
| event | concept:name | string | 1,595,923 | 0 |
| event | time:timestamp | date | 1,595,923 | 0 |
| event | org:resource | string | 1,595,923 | 0 |
| event | User | string | 1,595,923 | 0 |
| event | Cumulative net worth (EUR) | float | 1,595,923 | 0 |
| trace | concept:name | string | 251,734 | 0 |
| trace | Company | string | 251,734 | 0 |
| trace | Purchasing Document | string | 251,734 | 0 |
| trace | Item | string | 251,734 | 0 |
| trace | Vendor | string | 251,734 | 0 |
| trace | Name | string | 251,734 | 0 |
| trace | Source | string | 251,734 | 0 |
| trace | Document Type | string | 251,734 | 0 |
| trace | Item Type | string | 251,734 | 0 |
| trace | Item Category | string | 251,734 | 0 |
| trace | Purch. Doc. Category name | string | 251,734 | 0 |
| trace | Spend area text | string | 251,734 | 3,289 |
| trace | Spend classification text | string | 251,734 | 3,289 |
| trace | Sub spend area text | string | 251,734 | 3,289 |
| trace | GR-Based Inv. Verif. | boolean | 251,734 | 0 |
| trace | Goods Receipt | boolean | 251,734 | 0 |

Peak RSS of the XES profile: 75.8 MB, wall time 50.8 s.

## 2. BPI OCEL (`data/raw/bpi2019_ocel/BPIC19.jsonocel`, already extracted; no extraction was needed)

| Check | Measured | Plan value | Result |
| --- | --- | --- | --- |
| Top-level keys | `ocel:global-event`, `ocel:global-object`, `ocel:global-log`, `ocel:events` (dict keyed by id), `ocel:objects` (dict keyed by id) | n/a | recorded |
| Object types | PO 76,349; POItem 251,734; Vendor 1,975; Resource 627 (330,685 objects in total) | PO 76,349; POItem = XES cases | PO and POItem equal XES; Vendor equals XES distinct vendors; Resource 627 vs 628 (section 4) |
| Events | 1,595,923 | 1,595,923 (G3.2) | equal |
| Per-activity counts | 42 activities, **all 42 equal to the XES counts** | equal (G3.2) | equal |
| Events before 2018 / after 2019 | 318 / 2 | same as XES | equal |
| Objects per event (object map) | 3 objects (399,090 events), 4 objects (1,196,833 events) | n/a | recorded |
| Event ids | keys of `ocel:events` (numeric strings) | n/a | OCEL has ids; XES has none |
| Peak RSS of the OCEL profile | 35.1 MB, wall time 81.9 s | n/a | recorded |

## 3. Simulated P2P log (`data/raw/ocel_sim/02_p2p.xml`, 4,714,045 bytes)

OCEL 2.0 style XML (`object-types`, `event-types`, `objects`, `events`, `relationship`).

| Check | Measured | Plan value | Result |
| --- | --- | --- | --- |
| Objects | 4,493 (PO 870, Goods Receipt 858, Invoice 858, Payment 857, Purchase Requisition 1,000, Supplier 50) | 4,493 (G3.7); 870 orders | equal |
| Events | 8,300, all with ids (E1 ...) | 8,300 (G3.7) | equal |
| Event types | 12 (Create PR 1,000; Approve PR 900; Approve PO 900; Send PO to Supplier 900; Receive Goods 900; Receive Invoice 900; Make Payment 900; Three-way Match - Successful 823; Create PO (Batch) 457; Create PO 443; Reject PR 100; Three-way Match - Mismatch Found 77) | n/a | the 77 mismatch events match G3.7 |
| Event dates | **all 8,300 events dated 2024** | not stated in the plan | **flag**: outside the FY 2017–2019 window that G3.10 requires for any ERPNext projection of these events |

## 4. Open items and resolutions

| Item | Result |
| --- | --- |
| User count 628 (XES) vs 627 (OCEL Resource objects) | Resolved as an OCEL object-count gap. Events reference **628** distinct resource values in OCEL, the same count as XES User (and XES User equals org:resource). OCEL holds **627** Resource objects, and their `ocel:ovmap` is empty, so object ids are the only link. The raw id comparison is not meaningful (the id format differs). The XES count of 628 is the reliable one. |
| OCEL resource check | Done: 628 distinct event resource values in OCEL; 627 Resource objects; no resource values stored on the Resource objects |
| Activity counts XES vs OCEL | Resolved: equal for all 42 activities |

## 5. Postgres COPY memory and size (scratch schema `scratch_p3`, dropped after measurement)

| Item | Measured |
| --- | --- |
| Rows loaded | 100,000 in two COPY batches of 50,000 (both exit 0) |
| Row shape | 15 columns, text/int/numeric/timestamp/bytea, synthetic values (seeded); one btree index on (case, timestamp, sequence) |
| Peak RSS of the Python generator (`/usr/bin/time -v`) | 14.2 MB (wall 4.7 s) |
| Data path | The generator writes psql script to stdin; `psql` inside `ct-postgres-1` runs the COPY. No database credentials were passed to Python or read from `.env` |
| Postgres container memory (`docker stats`, sampled once per docker call) | idle 72.8 MiB; during COPY max 104.7 MiB (about 5 samples, coarse); after the drop 98.7 MiB. Limit 11.68 GiB |
| Heap size (100k rows) | 21.6 MB |
| Index size (100k rows) | 5.0 MB |
| Total (100k rows) | 26.6 MB |
| **Estimated on-disk size per 1M event rows** | about **266 MB** (heap about 216 MB, index about 50 MB). Synthetic values are narrower than real free text, so treat this as an estimate |
| Scratch schema after drop | removed (count of `scratch%` schemas: 0); core database size back to 18 MB |

Not measured in this pass: the 1.6M-event COPY and ERPNext projection rate (out of the data-part scope). The ERPNext rate and the unique-index cost on the bulk route are left for the ERPNext part of 3.1.

## 6. Disk and RAM

| Item | Measured |
| --- | --- |
| D: free before and after the COPY test | 53 GB and 53 GB (of 196 GB). The plan's stop threshold is 15 GB |
| Peak RSS of the streaming parsers | XES 75.8 MB; OCEL 35.1 MB; generator 14.2 MB. All far below the 1 GiB limit in 3.4 |
| Whole-BPI on-disk estimate | about 0.4 GB for the 1.6M events at the synthetic row size (1.6 × 266 MB) |

## 7. Differences from the plan (for plan amendment)

1. Event ids do not exist in the XES. The stager must derive a deterministic id (for example case + position in the trace) before ordering by `(timestamp, event_id)`.
2. Tie groups are 28,676 (covering 209,589 events), far more than the plan's "tied" flag implied. Ties must be ordered by the derived id.
3. The out-of-range events are 318 before 2018 (the 1948 rows are only 10 of them; 2017 alone has 223) and 2 after 2019. G3.4 counts must use the full set, not "the 1948 rows".
4. Distinct BPI users are 628 (608 non-batch plus 20 `batch_*`), not 627. The plan's 627 matches the OCEL Resource object count, which is one short of the 628 resource values the OCEL events reference. G3.3 should expect 628 for `ont.employee`, taken from the XES.
5. Distinct vendors are 1,975, the upper end of the plan's range.
6. The simulated P2P log is dated 2024. If it is projected to ERPNext, its dates need a decision, because G3.10 requires postings only in FY 2017–2019.

## 8. ERPNext document insert rate (task 3.1 leftover; task 3.18 bootstrap)

**Status: NOT MEASURED.** The rate run (50 PO → receipt → invoice chains on a throwaway site) is blocked: the local ERPNext MariaDB root password in `.env` does not match the password the existing `ct-db-1` volume was created with, so no site can be created or dropped. Changing the root password was denied by the auto-mode permission check, and no other route was taken. No rate value is recorded here.

Prepared and ready to run once root access to `ct-db-1` is available: the measurement script (insert + submit timed per PO, PR and PI; mappers timed separately, `set_posting_time` set, dates in FY 2019) and the runner that creates `ct-scratch-rate.localhost`, bootstraps it, runs the chains and drops the site.

Leftovers from the failed attempts: two partial sites, `ct-scratch-566981.localhost` and `ct-scratch-dbg.localhost` (created by `bench new-site` before its DB step failed; no data), and two admin-password entries for them in `.env`. The owner then approved new empty volumes (`ct_db_data_v2`, `ct_sites_v2`); those partial sites stayed on the old volume.

## 9. Synthetic layer, live run on the full ontology (task 3.9, 2026-12-14)

| Measure | Value |
| --- | --- |
| Full run (`python -m ct_loader.synth.run`) | 692 s, peak RSS 354 MB |
| Second identical run | 0 rows inserted or updated in every table; every generator's output hash equal |
| Purchase orders given an approver | 76,349; employees given a limit: 608 |
| Legal entities (synthetic LEIs) | 2,141; suppliers linked: 2,025 |
| Emails | 607 |
| Price-change events given before/after values | 12,423 |
| Live tests (`tests/smoke/test_synth_live.py`) | 7 passed; the two-runs test alone takes about 18 minutes |

Two defects only the live run showed, both fixed with tests: a `COPY` that read its rows from a server-side cursor on the same connection deadlocked (`copy_rows` now reads a batch first), and a second run inside one outer transaction met the temp table of the first (`temp_like` now drops it first).
