# Data credits and licences

This file lists every dataset the course uses, who made it, the licence it is published under,
and how we checked that. Read it before you publish anything built on this course.

Checked on 19 December 2026 against each publisher's own page (4TU.ResearchData, Zenodo, GLEIF).
Licences can change. Re-check the source page before any public release.

Status words:

- **Verified** means the publisher's page states the licence, and we read it.
- **Verified, file-level terms not checked** means the page states the licence, but we did not
  read the terms of the specific file we download.
- **Unverified** means we could not confirm the licence. Do not publish that material until it is
  confirmed.

## Datasets

### 1. BPI Challenge 2019, original event log

- **Use in the course:** the main event log. The land and stage steps load it
  (`BPI_Challenge_2019.xes`, about 729 MB). Weeks 1 to 3.
- **Citation:** B.F. van Dongen (2019). *BPI Challenge 2019*. 4TU.ResearchData.
  doi:10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1
- **Licence:** CC BY 4.0 (Creative Commons Attribution 4.0 International).
- **Status:** Verified (4TU dataset page, 19 Dec 2026).
- **Attribution you must keep:** credit van Dongen and 4TU.ResearchData, link the licence, and say
  if you changed the data.

### 2. BPI Challenge 2019, OCEL conversion

- **Use in the course:** the object-centric version of the same log, used to check the
  event-to-object links. It is a third-party conversion, not the original log.
- **Citation:** Khayatbashi, S., Hartig, O., Jalali, A. (2023). *BPI Challenge 2019 (OCEL)*,
  Version 1. 4TU.ResearchData. doi:10.4121/46a7e15b-10c7-4ab2-988d-ee67d8ea515a.v1
- **Licence:** CC BY 4.0.
- **Status:** Verified (4TU dataset page, 19 Dec 2026). The earlier project notes said "not
  stated". The current page states CC BY 4.0.
- **Attribution you must keep:** credit the conversion authors as well as van Dongen.

### 3. Event graph of BPI Challenge 2019

- **Use in the course:** optional. It is a reference graph for checking link correctness and for
  teaching. It is not a load source.
- **Citation:** D. Fahland and S. Esser, *Event Graph of BPI Challenge 2019*, 2021.
  4TU.ResearchData. doi:10.4121/14169614.v1. The page lists D. Fahland as author.
- **Licence:** CC BY 4.0.
- **Status:** Verified (4TU article page, 19 Dec 2026). The co-author S. Esser comes from the
  project's dataset record, not from the page.

### 4. Simulated object-centric logs: order-to-cash, procure-to-pay, hiring, hospital

- **Use in the course:** the simulated P2P log. Its procure-to-pay process is the main model for
  the course's process checks.
- **Citation:** A. Berti (Zenodo record 13879980). doi:10.5281/zenodo.13879980
- **Licence:** CC BY 4.0.
- **Status:** Verified (Zenodo record page, 19 Dec 2026).

### 5. Collection of seven object-centric event logs

- **Use in the course:** small test logs for the event-log connectors.
- **Citation:** A. Berti (Zenodo record 18333978). doi:10.5281/zenodo.18333978
- **Licence:** CC BY 4.0.
- **Status:** Verified (Zenodo record page, 19 Dec 2026).

### 6. Procure-to-payment OCEL 2.0 (Park and Tacke)

- **Use in the course:** a second procure-to-pay log, loaded from its SQLite file to feed a
  separate legacy source.
- **Citation:** G. Park and L. Tacke genannt Unterberg. *Procure-To-Payment (P2P) Object-centric
  Event Log in OCEL 2.0 Standard*. Zenodo record 8412920. doi:10.5281/zenodo.8412920
- **Licence:** CC BY 4.0.
- **Status:** Verified (Zenodo record page, 19 Dec 2026).

### 7. Enron emails as object-centric logs (10,000 messages)

- **Use in the course:** noise for the email connector. It supplies the structure of email threads.
  **No Enron names are used in exceptions or in the workbench.** Learners must not search for or
  reveal the real people in these emails.
- **Citation:** A. Berti, *Object-Centric Event Log (OCEL) of the Enron Email Dataset*. Zenodo
  record 18334093. doi:10.5281/zenodo.18334093
- **Licence:** CC BY 4.0 for this OCEL record.
- **Status:** Verified for the OCEL record (Zenodo page, 19 Dec 2026).
- **Unverified:** the terms of the original Enron email corpus, which this record is built from.
  We did not check them. Treat the underlying corpus as unverified until someone checks it.

### 8. GLEIF Golden Copy: Level 1 entities, Level 2 relationships, reporting exceptions

- **Use in the course:** the public LEI registry, used for the entity-matching exercises. The
  course uses **synthetic LEIs and company names** in the exercise data. Real GLEIF records are
  never placed next to the course's own invented misconduct.
- **Publisher:** Global Legal Entity Identifier Foundation (GLEIF).
- **Licence:** CC0 (no rights reserved). GLEIF's open-data page states that its data is
  "provided under a Creative Commons (CC0) license".
- **Status:** Verified for the open-data page. Verified, file-level terms not checked for the
  Golden Copy download files. The fetch script records the licence as "CC0 1.0". The page does not
  give a version, so keep "CC0" as the licence name until the download terms are checked.

## Generated and hand-written data (no third-party licence)

- **Synthetic enterprise data** (prices, payment terms, approval authority, LEIs, email threads,
  generated invoices and contracts). The course generates it from fixed seeds, and each generated
  value is tagged `synthetic` in the data. It is not copied from any real company or person. It
  carries the licence of this repository (AGPL-3.0).
- **Test fixtures** (for example `loader/tests/fixtures/bpi_mini.xes`). Their file headers say
  they are hand-written. They are not excerpts of the BPI logs. They carry the repository licence.

## Software named in the course

These are software licences, not data. They were not re-checked on the publishers' pages in this
pass.

- **ERPNext v16** (Frappe Technologies): GPL-3.0. Source: https://github.com/frappe/erpnext
- **pm4py** (conformance checks in `logic/conformance`): AGPL-3.0. Used only in that package.
- **GoRules Zen** (decision tables): MIT.
- **Docling** (document parsing) and the other Python libraries: see each package's own licence.

## This repository

The course repository is licensed AGPL-3.0 (`LICENSE`). Its datasets keep their own licences, as
listed above.

## Items still open

- The licence terms of the original Enron email corpus (item 7): unverified.
- The file-level terms of the GLEIF Golden Copy downloads (item 8): not checked.
- The GLEIF licence version: "CC0" on the page, "CC0 1.0" in the fetch script. Confirm before
  publishing.
