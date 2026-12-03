# Datasets — what to download, from where, and where it lands

Resolved on 2 Dec 2026 from each publisher's own API: Zenodo `api/records`, 4TU.ResearchData
`v2/articles`, and the GLEIF Golden Copy `publishes/latest`. Sizes are the download sizes.
Checksums are the publisher's MD5, except GLEIF, which publishes three times a day: record
the SHA-256 we compute at download in `raw.manifest` (DESIGN §5 "Land").

Layout follows `docs/YOU_PROVIDE.md`. `data/raw/` is git-ignored and is never committed.

## Required for P2P (Phases 1–7)

| # | Dataset | File | Size | MD5 | Licence | Lands in |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | BPI Challenge 2019, **original log** (van Dongen) | `BPI_Challenge_2019.xes` | 728.6 MB | `4eb909242351193a61e1c15b9c3cc814` | CC BY 4.0 | `data/raw/bpi2019/` |
| 2 | BPI Challenge 2019 **OCEL** (Khayatbashi et al.) | `BPIC19.zip` (+ `README.txt`) | 68.3 MB | `6890a7ff8d9af6b40c343489f39ddbbd` | CC BY 4.0 | `data/raw/bpi2019_ocel/` (extract) |
| 3 | Simulated OCELs: O2C, P2P, hiring, hospital (Berti) | `01_o2c.xml`, `02_p2p.xml`, `03_hiring.xml`, `04_hospital.xml` | 25.6 MB | see Zenodo 13879980 | CC BY 4.0 | `data/raw/ocel_sim/` |
| 4 | Collection of 7 OCELs (Berti) | `1_running-example.zip` … `7_windows_events.zip` | 7.9 MB | see Zenodo 18333978 | CC BY 4.0 | `data/raw/ocel_collection/` |
| 5 | **Park & Tacke P2P OCEL** (recommended by DESIGN §2, not in the brief) | `ocel2-p2p.xml`, `ocel2-p2p.sqlite` | 32.1 MB | `cb50e3ef…f42123`, `1a423826…befb515` | CC BY 4.0 | `data/raw/ocel_p2p_park/` |
| 6 | Enron emails as OCEL, **10k** (start small) | `enron_top_10000.zip` | 3.0 MB | `dcd9c4badaa3e566d8a7c620a0915a98` | CC BY 4.0 | `data/raw/enron_ocel/` |
| 7 | GLEIF Level 1 entities (publish of 2 Dec 2026, 3,513,659 records) | `…-gleif-goldencopy-lei2-golden-copy.csv.zip` | 513.0 MB | SHA-256 at download | CC0 | `data/raw/gleif/` |
| 8 | GLEIF Level 2 relationships (494,413 records) | `…-gleif-goldencopy-rr-golden-copy.csv.zip` | 24.6 MB | SHA-256 at download | CC0 | `data/raw/gleif/` |
| 9 | GLEIF reporting exceptions (6,518,579 records) | `…-gleif-goldencopy-repex-golden-copy.csv.zip` | 63.2 MB | SHA-256 at download | CC0 | `data/raw/gleif/` |

**Required total: about 1.47 GB to download.** Unzipped, GLEIF Level 1 grows to several GB,
so budget working disk (DESIGN §2).

## Optional

| Dataset | File | Size | Why optional |
| --- | --- | --- | --- |
| BPI 2019 event graph (Fahland, Esser), GraphML | `neo4j-bpic19-2021-02-17.graphml.zip` | 178.8 MB | Answer key for link correctness and graph teaching; **not a load source** (DESIGN §2) |
| BPI 2019 event graph, Neo4j 3.5 dump | `neo4j-bpic19-2021-02-17.dump` | 673.2 MB | Same content as the GraphML; skip unless Neo4j is used |
| Enron 100k / all mails | `enron_top_100000.zip` / `enron_all_mails.zip` | 43.8 / 173.0 MB | Retrieval noise at scale for Phase 8 |

## Not downloaded

- **ERPNext source:** we run ERPNext v16.61.x from frappe_docker images (CLAUDE.md).
- **OFBiz:** dropped from scope (DESIGN §1 #16).
- **open-foundry:** a git submodule of our fork of https://github.com/syzygyhack/open-foundry (Apache-2.0, v0.4.1 of 28 Nov 2026), not a dataset.

## Source URLs (for the fetch script)

- 4TU, BPI 2019 original: https://data.4tu.nl/file/35ed7122-966a-484e-a0e1-749b64e3366d/864493d1-3a58-47f6-ad6f-27f95f995828 (DOI 10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1)
- 4TU, BPI 2019 OCEL: https://data.4tu.nl/file/46a7e15b-10c7-4ab2-988d-ee67d8ea515a/ae11f6ca-2824-407d-98ea-ec8bc456e714 (DOI 10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1)
- 4TU, BPI 2019 graph: dataset `dc66ef2b-cd5e-436f-a3fb-ebaf9ece54a3` (DOI 10.4121/14169614.v1)
- Zenodo records 13879980, 18333978, 18334093 and 8412920: `https://zenodo.org/api/records/<id>` lists each file with its download link and MD5.
- GLEIF: resolve the newest URLs at run time from https://goldencopy.gleif.org/api/v2/golden-copies/publishes/latest (`lei2`, `rr`, `repex` → `full_file.csv.url`). Never hard-code a dated URL.

## Where the data lives once ingested (source placement for the demo)

The brief asks for data segregated across every kind of source. In the reference build,
the public datasets are deliberately spread across source systems, so each Phase 1 connector
reads a real system, not just a folder:

| Source system (connector) | Holds | Origin |
| --- | --- | --- |
| S3 (MinIO locally, S3 in ap-south-1) — `s3` | BPI XES and OCEL raw files; landing zone for everything | Datasets 1–2 |
| Local files / share — `local_files` | Simulated and collection OCELs, Park & Tacke | Datasets 3–5 |
| Event logs — `xes`, `ocel` | Parsed from the files above into `stg` | Datasets 1–5 |
| CSV/Excel — `tabular`, `gleif` | GLEIF CSVs; generated supplier and contract trackers (Excel) | Datasets 7–9; synthetic |
| Database — `mysql_mariadb`, `erpnext` | ERPNext's MariaDB (read-only) and REST, after the projection | Phase 3 output |
| Database — `postgres_cdc` | A separate "legacy procurement" Postgres loaded from the Park & Tacke SQLite | Dataset 5 |
| Email — via `ocel` + generated threads | Enron structure as noise; generated supplier threads for planted cases | Dataset 6; synthetic |
| SharePoint — `sharepoint` (mocked unless `SHAREPOINT_*` is set) | Folder tree of generated contracts, invoices (PDF) and scanned images, with per-folder permissions | Synthetic, tagged |
| PDF/images — `documents` (Docling) | The SharePoint and S3 documents above | Synthetic, tagged |

Every generated file is seeded and tagged `synthetic`. In Phase 8, the owner's synthetic
enterprise dataset replaces or extends this placement.

## Credits

Copy into `DATA_CREDITS.md` and course material (DESIGN §16). The 4TU API reports **CC BY 4.0
for both the original BPI 2019 log and its OCEL conversion**. DESIGN §2 had both as
"confirm", so this resolves EXECUTION_PLAN G12 for those two datasets.
