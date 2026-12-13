# Phase 3 — Loader spec: tasks 3.2, 3.3, 3.4, 3.5, 3.7, 3.8

Written by Opus on 13 Dec 2026 for Haiku 5.5 (tests first, then code). Sources: `PHASE_3_PLAN.md`
(approved), kit DESIGN §4/§5/§10, `docs/ONTOLOGY_REQUIREMENTS.md` (binding, §6), ADR-6/11/13/14/15/16,
migrations 0001–0006, `bridge/keys.py`, `bridge/ont_hash.py`, `bridge/fixture.py`, `dq.py`, and a read of
`data/raw/ocel_sim/02_p2p.xml` (numbers in §6 were recomputed from the file on 13 Dec 2026), and
`PHASE_3_MEASUREMENTS.md` (task 3.1). Items marked **[M]** come from that file. Facts used here:
no event id in the XES (derived, §4.2); every listed attribute present, `User` never empty and equal
to `org:resource`; the three spend texts empty on 3,289 traces; 318 events before 2018 (10 from 1948)
and 2 after 2019; 28,676 (case, timestamp, activity) tie groups covering 209,589 events; **628**
distinct users (608 + 20 `batch_*`); **1,975** vendors; the simulated log is dated 2024.

**Plan amendments this spec makes (for ADR-17):** G3.3 expects `ont.employee` (BPI) = **628**, not
627: the XES `User` set is the source of `Employee` because every BPI event carries it, and OCEL's 627
Resource objects are one short of the 628 resource values its own events reference (MEASUREMENTS §4).
G3.4 counts the full out-of-range set (318 `PRE_2018`, 2 `FUTURE`), not only the 1948 rows. G3.3
supplier count is exactly 1,975.

## 0. Rules that apply to every task

- Keys: `ct_dataplane.bridge.keys.make_key(prefix, source, natural)`; sources `bpi`, `sim`, `ct`. Never
  build a key by string concatenation in Python; in SQL use the `ct_key()` SQL function (§2) which
  applies the same character rule.
- Hash: `ct_dataplane.bridge.ont_hash.ont_hash(TypeName, props)` is the only definition of `_ont_hash`.
  It is computed in Python on rows streamed from a set-based SQL query (§7.2). Never re-implement it in SQL.
- Money: `Decimal`, rounded half-up to 2 dp only when written to an `ont` `numeric(18,2)` column
  (`round(x::numeric, 2)` in SQL). `stg` keeps the source text and an unrounded `numeric`.
- Time: every timestamp without a zone is UTC. `stg` keeps the source text (`ts_raw`) unchanged.
- Order: anything ordered uses `(occurred_at, event_id)`; ties never reordered, only flagged.
- Idempotency: every write is an upsert that changes a row only when its content hash differs, and
  every step reports `inserted / updated / unchanged / deleted` (deleted is always 0 in these tasks:
  nothing deletes from `stg` or `ont`; rows that disappear from the source are counted as `stale`).
- Login: `ct_app` then `SET ROLE ct_loader` (§2). No task uses the owner login except the migration.
- Every run writes one `ops.load_run` row (§2) with its counts.
- No wall clock, `uuid4`, `hash()`, set iteration or dict-order dependence in anything that is hashed.

## 1. Task split (files are disjoint; run in this order)

| Wave | Task | Owner files (only these) | Tests (only these) |
| --- | --- | --- | --- |
| W0 | 3.2 migration + shared loader core | `infra/postgres/migrations/0007_stg_bpi.sql`, `loader/pyproject.toml`, `loader/src/ct_loader/db.py`, `loader/src/ct_loader/runlog.py`, `loader/src/ct_loader/upsert.py` | `tests/smoke/test_stg_bpi_live.py`, `loader/tests/test_upsert.py`, `loader/tests/test_db.py` |
| W1 ‖ | 3.3 land | `loader/src/ct_loader/land.py` | `loader/tests/test_land.py`, `tests/smoke/test_land_live.py` |
| W1 ‖ | 3.4 XES stager | `loader/src/ct_loader/stage_xes.py`, `loader/tests/fixtures/bpi_mini.xes` | `loader/tests/test_stage_xes.py`, `tests/smoke/test_stage_xes_live.py` |
| W1 ‖ | 3.5 simulated log | `loader/src/ct_loader/sim_p2p.py`, `loader/tests/fixtures/sim_mini.xml` | `loader/tests/test_sim_p2p.py`, `tests/smoke/test_sim_p2p_live.py` (G3.7) |
| W1 ‖ | 3.7 DQ flags | `loader/src/ct_loader/dq_bpi.py`, `dataplane/src/ct_dataplane/dq.py` (one section), `dataplane/src/ct_dataplane/dq_report.py` (call it) | `loader/tests/test_dq_bpi.py`, `dataplane/tests/test_dq.py` (new cases only), `tests/smoke/test_dq_bpi_live.py` |
| W2 | 3.8 ontology builder | `loader/src/ct_loader/build_ont/__init__.py`, `build_ont/sql.py`, `build_ont/types.py`, `build_ont/links.py`, `build_ont/run.py`, `infra/postgres/migrations/0008_ont_catalog_bpi.sql` | `loader/tests/test_build_ont_*.py`, `tests/smoke/test_build_ont_live.py` |

W0 is small and goes first (one agent); W1 is four agents in parallel; 3.8 waits for 3.4 and 3.7 only
for its live test (its unit tests run on fixtures). 3.5 uses `upsert.py` from W0 and does not import
`build_ont`. Makefile targets are task 3.21 (Sonnet); each module has a `main(argv) -> int` CLI
(`python -m ct_loader.<module>`), so the Makefile only calls them.

## 2. Task 3.2 — `0007_stg_bpi.sql` (exact DDL) and the shared core

`make db-migrate` concatenates every migration into one transaction, so the file must be idempotent
(`IF NOT EXISTS`, `DROP POLICY IF EXISTS`, `CREATE OR REPLACE`). Header comment in the 0006 style.

### 2.1 DDL

```sql
-- Phase 3, task 3.2: typed stg tables for BPI 2019 (XES and OCEL) and the simulated P2P log,
-- the load-run log, the land function and the loader role. Idempotent.
--   ct_loader  NOLOGIN. Writes the typed stg tables and ont (insert/update, never delete), reads
--              raw.manifest. ct_app reaches it only through SET ROLE (same pattern as ct_bridge, ADR-16).

-- 1. Role ---------------------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_loader') THEN
        CREATE ROLE ct_loader NOLOGIN;
    END IF;
END
$$;
ALTER ROLE ct_loader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_loader TO ct_app WITH INHERIT FALSE, SET TRUE;

-- 2. Key helper (same character rule as bridge/keys.py make_key) ------------------------------------
CREATE OR REPLACE FUNCTION stg.ct_key(p_prefix text, p_source text, p_natural text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT p_prefix || '.' || p_source || '.' || regexp_replace(p_natural, '[^A-Za-z0-9._@-]', '-', 'g') $$;

-- 3. BPI 2019 XES ---------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg.bpi_case (
    case_id                   text NOT NULL,           -- trace concept:name [M]
    purchasing_document       text NOT NULL,
    item                      text NOT NULL,
    company                   text NOT NULL,
    vendor                    text NOT NULL,
    vendor_name               text,
    document_type             text,
    item_type                 text,
    item_category             text,
    spend_area_text           text,
    sub_spend_area_text       text,
    spend_classification_text text,
    gr_based_inv_verif        boolean,
    goods_receipt             boolean,
    source                    text,
    doc_category_name         text,
    attrs                     jsonb NOT NULL,          -- every trace attribute as written (ADR-13 item 4)
    _load_id                  text NOT NULL,
    _loaded_at                timestamptz NOT NULL,
    _row_hash                 text NOT NULL,
    CONSTRAINT bpi_case_pkey PRIMARY KEY (case_id),
    CONSTRAINT bpi_case_row_hash_check CHECK (_row_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS bpi_case_po_idx ON stg.bpi_case (company, purchasing_document);
CREATE INDEX IF NOT EXISTS bpi_case_vendor_idx ON stg.bpi_case (vendor);

CREATE TABLE IF NOT EXISTS stg.bpi_event (
    event_id      text NOT NULL,                       -- <case_id>.<seq zero-padded to 4>
    case_id       text NOT NULL,
    seq           integer NOT NULL,                    -- 1-based position in the trace, file order
    activity      text NOT NULL,
    ts_raw        text NOT NULL,                       -- time:timestamp exactly as written
    occurred_at   timestamptz NOT NULL,
    user_code     text,                                -- event attribute User [M]
    org_resource  text,                                -- org:resource [M]
    net_worth_raw text,                                -- Cumulative net worth (EUR), as written [M]
    net_worth_eur numeric,                             -- unrounded parse of net_worth_raw
    attrs         jsonb NOT NULL,
    ts_quality    text NOT NULL DEFAULT 'OK',
    tie_group     text,
    _load_id      text NOT NULL,
    _loaded_at    timestamptz NOT NULL,
    _row_hash     text NOT NULL,
    CONSTRAINT bpi_event_pkey PRIMARY KEY (event_id),
    CONSTRAINT bpi_event_case_seq_key UNIQUE (case_id, seq),
    CONSTRAINT bpi_event_case_fk FOREIGN KEY (case_id) REFERENCES stg.bpi_case (case_id),
    CONSTRAINT bpi_event_seq_check CHECK (seq BETWEEN 1 AND 9999),
    CONSTRAINT bpi_event_ts_quality_check CHECK (ts_quality IN ('OK', 'PRE_2018', 'FUTURE', 'TIED')),
    CONSTRAINT bpi_event_row_hash_check CHECK (_row_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX IF NOT EXISTS bpi_event_order_idx ON stg.bpi_event (occurred_at, event_id);
CREATE INDEX IF NOT EXISTS bpi_event_activity_idx ON stg.bpi_event (activity, case_id);
CREATE INDEX IF NOT EXISTS bpi_event_user_idx ON stg.bpi_event (user_code);

-- 4. BPI 2019 OCEL (task 3.6 fills these; DDL only here) ------------------------------------------
CREATE TABLE IF NOT EXISTS stg.ocel_object (
    object_id   text NOT NULL,
    object_type text NOT NULL,
    attrs       jsonb NOT NULL,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT ocel_object_pkey PRIMARY KEY (object_id)
);
CREATE TABLE IF NOT EXISTS stg.ocel_event (
    event_id    text NOT NULL,
    event_type  text NOT NULL,
    ts_raw      text NOT NULL,
    occurred_at timestamptz NOT NULL,
    attrs       jsonb NOT NULL,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT ocel_event_pkey PRIMARY KEY (event_id)
);
CREATE TABLE IF NOT EXISTS stg.ocel_e2o (
    event_id   text NOT NULL,
    object_id  text NOT NULL,
    qualifier  text NOT NULL,
    _load_id   text NOT NULL,
    _loaded_at timestamptz NOT NULL,
    CONSTRAINT ocel_e2o_pkey PRIMARY KEY (event_id, object_id, qualifier),
    CONSTRAINT ocel_e2o_event_fk FOREIGN KEY (event_id) REFERENCES stg.ocel_event (event_id)
);
CREATE INDEX IF NOT EXISTS ocel_e2o_object_idx ON stg.ocel_e2o (object_id);
CREATE INDEX IF NOT EXISTS ocel_event_type_idx ON stg.ocel_event (event_type);

-- 5. Simulated P2P log (ONTOLOGY_REQUIREMENTS §6) ------------------------------------------------
CREATE TABLE IF NOT EXISTS stg.sim_object (
    object_id   text NOT NULL,                         -- e.g. PO3411, Invoice8363
    object_type text NOT NULL,                         -- e.g. 'Purchase Order'
    attrs       jsonb NOT NULL,                        -- {name: text as written}
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT sim_object_pkey PRIMARY KEY (object_id),
    CONSTRAINT sim_object_type_check CHECK (object_type IN ('Purchase Requisition', 'Purchase Order',
        'Goods Receipt', 'Invoice', 'Payment', 'Supplier'))
);
CREATE TABLE IF NOT EXISTS stg.sim_event (
    event_id    text NOT NULL,                         -- e.g. E1
    event_no    integer NOT NULL,                      -- numeric part of event_id, for ordering
    event_type  text NOT NULL,
    ts_raw      text NOT NULL,
    occurred_at timestamptz NOT NULL,
    user_code   text,
    cost_center text,
    location    text,
    attrs       jsonb NOT NULL,
    ts_quality  text NOT NULL DEFAULT 'OK',
    tie_group   text,
    _load_id    text NOT NULL,
    _loaded_at  timestamptz NOT NULL,
    _row_hash   text NOT NULL,
    CONSTRAINT sim_event_pkey PRIMARY KEY (event_id),
    CONSTRAINT sim_event_no_key UNIQUE (event_no),
    CONSTRAINT sim_event_ts_quality_check CHECK (ts_quality IN ('OK', 'PRE_2018', 'FUTURE', 'TIED'))
);
CREATE TABLE IF NOT EXISTS stg.sim_e2o (
    event_id   text NOT NULL,
    object_id  text NOT NULL,
    qualifier  text NOT NULL,                          -- as written ('None' in this file)
    ordinal    integer NOT NULL,                       -- position in the event's <objects>
    _load_id   text NOT NULL,
    _loaded_at timestamptz NOT NULL,
    CONSTRAINT sim_e2o_pkey PRIMARY KEY (event_id, object_id, qualifier),
    CONSTRAINT sim_e2o_event_fk FOREIGN KEY (event_id) REFERENCES stg.sim_event (event_id),
    CONSTRAINT sim_e2o_object_fk FOREIGN KEY (object_id) REFERENCES stg.sim_object (object_id)
);
CREATE INDEX IF NOT EXISTS sim_e2o_object_idx ON stg.sim_e2o (object_id);

-- 6. Load runs ---------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ops.load_run (
    load_id       text NOT NULL,                       -- <step>-<UTC yyyymmddThhmmssZ>
    step          text NOT NULL,
    source_system text,
    file_sha256   text,
    started_at    timestamptz NOT NULL,
    finished_at   timestamptz,
    status        text NOT NULL,
    counts        jsonb NOT NULL DEFAULT '{}'::jsonb,  -- {table: {inserted, updated, unchanged, stale}}
    CONSTRAINT load_run_pkey PRIMARY KEY (load_id),
    CONSTRAINT load_run_step_check CHECK (step IN ('land', 'stage_xes', 'stage_ocel', 'dq_bpi',
        'sim_p2p', 'build_ont', 'crosscheck', 'synth', 'project')),
    CONSTRAINT load_run_status_check CHECK (status IN ('running', 'ok', 'failed')),
    CONSTRAINT load_run_sha_check CHECK (file_sha256 IS NULL OR file_sha256 ~ '^[0-9a-f]{64}$')
);

-- 7. Land: one file version with its licence, through raw.accept_version ---------------------------
GRANT UPDATE (licence) ON raw.manifest TO ct_writer;

CREATE OR REPLACE FUNCTION raw.land_file(
    p_source_system  text,
    p_source_uri     text,
    p_content_hash   text,
    p_mime_type      text,
    p_source_version text,
    p_modified_at    timestamptz,
    p_ingested_at    timestamptz,
    p_load_id        text,
    p_blob_ref       text,
    p_licence        text,
    p_principals     text[]
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    v_new boolean;
BEGIN
    IF p_licence IS NULL OR p_licence = '' OR p_licence = 'unknown' THEN
        RAISE EXCEPTION 'a landed file needs its licence';
    END IF;
    v_new := raw.accept_version(p_source_system, p_source_uri, p_content_hash, p_mime_type,
        p_source_version, p_modified_at, p_ingested_at, p_load_id, NULL, p_blob_ref, p_principals);
    -- The licence is written once: only a row still marked 'unknown' changes.
    UPDATE raw.manifest SET licence = p_licence
    WHERE source_system = p_source_system AND source_uri = p_source_uri
      AND content_hash = p_content_hash AND licence = 'unknown';
    RETURN v_new;
END
$$;
ALTER FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    OWNER TO ct_writer;
REVOKE ALL ON FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    FROM PUBLIC;

-- 8. Grants -----------------------------------------------------------------------------------------
-- New stg tables: no RLS (not per-location content); ct_reader and ct_ingest get nothing on them.
REVOKE ALL ON stg.bpi_case, stg.bpi_event, stg.ocel_object, stg.ocel_event, stg.ocel_e2o,
    stg.sim_object, stg.sim_event, stg.sim_e2o, ops.load_run FROM PUBLIC;
REVOKE ALL ON FUNCTION stg.ct_key(text, text, text) FROM PUBLIC;

GRANT USAGE ON SCHEMA raw, stg, ops, ont TO ct_loader;
GRANT SELECT ON raw.manifest TO ct_loader;
DROP POLICY IF EXISTS loader_read ON raw.manifest;
CREATE POLICY loader_read ON raw.manifest FOR SELECT TO ct_loader USING (true);
GRANT EXECUTE ON FUNCTION raw.land_file(text, text, text, text, text, timestamptz, timestamptz, text, text, text, text[])
    TO ct_loader;
GRANT EXECUTE ON FUNCTION stg.ct_key(text, text, text) TO ct_loader;
GRANT SELECT, INSERT, UPDATE ON stg.bpi_case, stg.bpi_event, stg.ocel_object, stg.ocel_event,
    stg.ocel_e2o, stg.sim_object, stg.sim_event, stg.sim_e2o TO ct_loader;
GRANT SELECT, INSERT, UPDATE ON ops.load_run TO ct_loader;
-- ont: insert and update only; no DELETE, no TRUNCATE (ADR-6: ont keeps the full history).
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA ont TO ct_loader;
REVOKE INSERT, UPDATE ON ont.property FROM ct_loader;   -- the catalog changes only by migration
```

Notes: the `ont` grant is here, not in 0008, so 3.5 can write `ont` without waiting for 3.8; it runs
after 0006 in file order. `ct_app` keeps its `ct_ingest` and `ct_bridge` memberships unchanged. This
adds a third `SET ROLE`-only membership to `ct_app` (ADR-15 item 1 as amended by ADR-16 item 3); record
it in ADR-17 (task 3.24).

### 2.2 Shared core (W0, same agent)

- `loader/pyproject.toml`: `dependencies = ["ct-dataplane", "psycopg[binary]>=3.2"]`, with the uv
  workspace source for `ct-dataplane` in the same form the root `pyproject.toml` uses.
- `ct_loader/db.py`
  - `def connect_loader(values: Mapping[str, str] | None = None) -> psycopg.Connection[tuple[object, ...]]`:
    `connect_app(values or settings())`, then `SET ROLE ct_loader` and `SET TIME ZONE 'UTC'`; autocommit off.
  - `def new_load_id(step: str, now: datetime) -> str`: `f"{step}-{now:%Y%m%dT%H%M%SZ}"` (UTC; `now` injected).
- `ct_loader/runlog.py`
  - `@dataclass(frozen=True) class TableCounts: inserted: int; updated: int; unchanged: int; stale: int = 0`
  - `def start(conn, *, step, load_id, started_at, source_system=None, file_sha256=None) -> None`
  - `def finish(conn, *, load_id, status, counts: Mapping[str, TableCounts], finished_at) -> None`
  - `def is_noop(counts: Mapping[str, TableCounts]) -> bool`: every table has inserted == updated == 0.
  - `def format_counts(counts) -> str`: one line per table, `table inserted=… updated=… unchanged=… stale=…`
    sorted by table; every CLI prints it.
- `ct_loader/upsert.py` (used by 3.4, 3.5, 3.8)
  - `def temp_like(cur, table: str) -> str`: `CREATE TEMP TABLE tmp_<schema>_<name> (LIKE <table>
    INCLUDING DEFAULTS) ON COMMIT DROP`; returns the temp name.
  - `def copy_rows(cur, temp: str, columns: Sequence[str], rows: Iterable[Sequence[object]]) -> int`:
    `COPY <temp> (<columns>) FROM STDIN` with `write_row`; returns the row count.
  - `def merge(cur, *, target, temp, columns, key, compare, keep_on_update=()) -> TableCounts` runs:

```sql
WITH up AS (
    INSERT INTO <target> AS o (<columns>)
    SELECT <columns> FROM <temp>
    ON CONFLICT (<key>) DO UPDATE SET <c = EXCLUDED.c, for c in columns − key − keep_on_update>
    WHERE (<o.c for c in compare>) IS DISTINCT FROM (<EXCLUDED.c for c in compare>)
    RETURNING (xmax = 0) AS ins
)
SELECT count(*) FILTER (WHERE ins), count(*) FILTER (WHERE NOT ins), (SELECT count(*) FROM <temp>) FROM up;
```

    It returns `TableCounts(inserted, updated, staged − inserted − updated)`. `compare` is the row-hash
    column plus, for `ont` tables, every link column (links are not in `_ont_hash`). `keep_on_update`
    lists columns an update must not overwrite (`ts_quality`, `tie_group` in stg). Since `_load_id` and
    `_loaded_at` change only through the `SET` of a row that passed the `WHERE`, an unchanged row keeps
    the load id of the run that last changed it. Identifiers are checked against `^[a-z_][a-z0-9_.]*$`
    before formatting; no data value is ever formatted into SQL.
  - `def stale(cur, *, target, temp, key, scope_sql) -> int`: target rows in scope (e.g.
    `_src_system = 'bpi'`) whose key is not in the temp table. Counted and reported, never deleted.
  - `merge` runs `ANALYZE <temp>` first when the temp holds more than 10,000 rows.
  - `ORG_ID: Final = make_key("org", "ct", "main")` and `def ensure_org(cur, *, load_id, loaded_at) -> TableCounts`:
    upserts the one `ont.organization` row (`_src_system 'ct'`, `_src_record_id 'main'`, name
    `Control Tower`, `_ont_hash` from `ont_hash("Organization", …)`). 3.5 and 3.8 both call it.
  - `def hash_row(type_name: str, row: Mapping[str, object]) -> str`: maps snake_case columns to the
    camelCase properties of `OBJECT_PROPERTIES[type_name]` (`bridge.provenance.camel_case`; `_src_system`
    → `srcSystem`, `_src_record_id` → `srcRecordId`, `org_id` → `orgId`), drops every other column
    (links, `_load_id`, `_loaded_at`, `_ont_hash`) and returns `ont_hash(type_name, props)`.

### 2.3 Tests (3.2)

- `tests/smoke/test_stg_bpi_live.py`: `test_stg_tables_exist` (8 tables, columns and constraint names as
  above); `test_migration_idempotent` (apply 0007 twice in one transaction: no error);
  `test_ct_loader_role_flags` (NOLOGIN, no superuser/createrole/bypassrls; in `pg_auth_members` the
  `ct_app` membership has `inherit_option = false`, `set_option = true`);
  `test_ct_loader_cannot_delete_ont` (`SET ROLE ct_loader; DELETE FROM ont.supplier WHERE false` raises
  `InsufficientPrivilege`); `test_ct_loader_cannot_write_property`; `test_ct_reader_cannot_read_bpi_event`;
  `test_ct_app_without_set_role_cannot_write_stg_bpi`; `test_land_file_requires_licence`;
  `test_land_file_is_definer_owned_by_ct_writer`; `test_ct_key_matches_make_key` (20 naturals incl.
  space, `:`, `#`, `/`, `é`: `stg.ct_key(...) == make_key(...)`).
- `loader/tests/test_upsert.py`: `merge` SQL for a 3-column table equals the expected text; a bad
  identifier raises `ValueError`; counts arithmetic; `keep_on_update` columns are absent from the `SET`.
- `loader/tests/test_db.py`: `new_load_id("land", datetime(2026, 12, 13, 9, 5, 7, tzinfo=UTC)) ==
  "land-20261213T090507Z"`; `connect_loader` issues `SET ROLE ct_loader` (fake connection).

## 3. Task 3.3 — Land (`ct_loader/land.py`)

Copies the verified rows of `data/raw/manifest.jsonl` into `raw.manifest` through `raw.land_file`, and
gives every stager a hash check.

- `PHASE3_FILES: Final[tuple[str, ...]]` (relative to `data/raw/`): `bpi2019/BPI_Challenge_2019.xes`,
  `bpi2019_ocel/BPIC19.zip`, `ocel_sim/02_p2p.xml`, and the three `gleif/20261202-0000-gleif-goldencopy-*.csv.zip`.
  The extracted `BPIC19.jsonocel` is not landed: 3.6 streams it from the landed zip.
- Row mapping: `source_system` = manifest `dataset`; `source_uri` = `data/raw/<relative_path>`;
  `content_hash` = manifest `sha256`; `mime_type` = `application/xml` (`.xes`, `.xml`), `application/zip`
  (`.zip`); `source_version` = `gleif_publish_date` if set, else `source_page`; `modified_at` =
  `downloaded_at`; `ingested_at` = injected now; `blob_ref` = `file:data/raw/<relative_path>`;
  `licence` = manifest `licence`; principals `("group:process",)` for event logs and
  `("group:reference",)` for GLEIF (confirm these equal `PROCESS`/`REFERENCE` in `ct_dataplane/demo.py`;
  use the demo's constants if they differ).
- Signatures:
  - `@dataclass(frozen=True) class ManifestEntry: dataset: str; relative_path: str; sha256: str; licence: str;
    source_version: str; downloaded_at: datetime; verified: bool`
  - `def read_manifest(path: Path) -> dict[str, ManifestEntry]` (keyed by relative path)
  - `def file_sha256(path: Path, chunk: int = 1 << 20) -> str` (streamed)
  - `class LandError(RuntimeError)`
  - `def check_files(root: Path, entries: Mapping[str, ManifestEntry], files: Sequence[str]) -> None`:
    every file exists, `verified` is true and its streamed SHA-256 equals the manifest's; else
    `LandError` naming the file and nothing is landed.
  - `def land(conn, root: Path, *, files=PHASE3_FILES, load_id: str, now: datetime) -> int`: one
    transaction, `SELECT raw.land_file(...)` per file in `files` order; returns the number of new versions.
  - `def verify(conn, root: Path, relative_path: str) -> str`: streamed SHA-256 equals the latest
    `raw.manifest.content_hash` for `data/raw/<relative_path>` (`ORDER BY manifest_id DESC LIMIT 1`);
    returns it, else `LandError` ("not landed" or "changed since landing"). Every stager calls this
    first and stores the hash in `ops.load_run.file_sha256`.
  - `def main(argv) -> int`: `--root` (default `REPO_ROOT/data/raw`); prints `landed new=<n> of <m>`.
- Tests `loader/tests/test_land.py` (tmp dir with three small files and a matching `manifest.jsonl`):
  `test_read_manifest_fields`, `test_check_files_ok`, `test_check_files_refuses_changed_file` (one byte
  changed → `LandError`, fake executor saw no call), `test_check_files_refuses_unverified`,
  `test_land_calls_land_file_in_order` (fake executor: argument tuples exact),
  `test_verify_refuses_unlanded`, `test_verify_refuses_changed`.
  `tests/smoke/test_land_live.py`: `test_land_twice_second_is_noop` (second `land` returns 0, row count
  in `raw.manifest` unchanged), `test_licence_written` (all six rows have the manifest licence),
  `test_verify_matches_after_land`.

## 4. Task 3.4 — Streaming XES stager (`ct_loader/stage_xes.py`)

### 4.1 Attribute names [M]

```python
ATTR_CASE_ID = "concept:name"  # trace
ATTR_PURCH_DOC = "Purchasing Document"  # trace
ATTR_ITEM = "Item"
ATTR_COMPANY = "Company"
ATTR_VENDOR = "Vendor"
ATTR_VENDOR_NAME = "Name"
ATTR_DOC_TYPE = "Document Type"
ATTR_ITEM_TYPE = "Item Type"
ATTR_ITEM_CATEGORY = "Item Category"
ATTR_SPEND_AREA = "Spend area text"
ATTR_SUB_SPEND_AREA = "Sub spend area text"
ATTR_SPEND_CLASS = "Spend classification text"
ATTR_GR_BASED_IV = "GR-Based Inv. Verif."
ATTR_GOODS_RECEIPT = "Goods Receipt"
ATTR_SOURCE = "Source"
ATTR_DOC_CATEGORY = "Purch. Doc. Category name"
ATTR_ACTIVITY = "concept:name"  # event
ATTR_TIMESTAMP = "time:timestamp"
ATTR_USER = "User"
ATTR_RESOURCE = "org:resource"
ATTR_NET_WORTH = "Cumulative net worth (EUR)"
```

A missing optional attribute gives NULL. A trace without case id, Purchasing Document, Item, Company or
Vendor, or an event without activity or timestamp, stops the run with `StageError` naming the case
(the file is fixed and landed; 3.1 confirms none exist). Booleans: `"true"`/`"false"` (any case), other
text → NULL (the text stays in `attrs`). Empty spend texts (3,289 traces [M]) are stored as NULL;
`attrs` keeps the empty string. The XES has no event id [M]: `event_id` is positional and stable
because the file is hash-checked before staging.

### 4.2 Parsing and batching

- `xml.etree.ElementTree.iterparse(path, events=("start", "end"))`; take the root from the first
  `start`; on `end` of an `event` element read its children; on `end` of a `trace`, yield one `Trace`,
  then `trace.clear()` and `root.clear()` (frees the parsed trees; RSS stays flat). Local trusted file:
  the `# noqa: S314` note of `xes_ocel.py` applies (ADR-14 item C still open).
- Children are read as in `xes_ocel._attributes`: `key` → `value` text; a `list` child → list of the
  nested values. `attrs` holds them all, as written.
- `event_id = f"{case_id}.{seq:04d}"`, `seq` 1-based in file order within the trace. With 209,589
  events in tie groups [M], this is the tie-breaker: global order is `(occurred_at, event_id)`, order
  within a case is `(occurred_at, seq)`, which keeps the file order of tied events (zero-padding makes
  the text order equal to the numeric order). Nothing downstream may order by activity.
- `occurred_at = datetime.fromisoformat(ts_raw)`, a naive value taken as UTC; `net_worth_eur =
  Decimal(net_worth_raw)` or NULL when it does not parse (raw text kept).
- `_row_hash` = SHA-256 of `json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
  over every source column of the row (everything except `_load_id`, `_loaded_at`, `_row_hash`,
  `ts_quality`, `tie_group`); `occurred_at` as `%Y-%m-%dT%H:%M:%S.%fZ` in UTC, `net_worth_eur` as `str`.
- Batches of `batch_size` events (default 50,000; whole traces, so a batch may run slightly over). Per
  batch, one transaction: `temp_like` + `copy_rows` + `merge` for `stg.bpi_case` first, then
  `stg.bpi_event` (FK), `compare=("_row_hash",)`, `keep_on_update=("ts_quality", "tie_group")`; commit.
  A crash loses at most one batch; a re-run is safe.
- Every staged key is also copied into a session temp table `seen_case(case_id)` / `seen_event(event_id)`
  (`ON COMMIT PRESERVE ROWS`); at the end `stale()` counts stg rows not seen (expected 0).

### 4.3 Signatures

```python
@dataclass(frozen=True)
class CaseRow: ...  # the stg.bpi_case source columns, in DDL order, plus attrs


@dataclass(frozen=True)
class EventRow: ...  # the stg.bpi_event source columns, in DDL order, plus attrs


@dataclass(frozen=True)
class Trace:
    case: CaseRow
    events: tuple[EventRow, ...]


class StageError(RuntimeError): ...


def iter_traces(path: Path) -> Iterator[Trace]: ...
def row_hash(values: Mapping[str, object]) -> str: ...
def stage(
    conn, path: Path, *, load_id: str, loaded_at: datetime, batch_size: int = 50_000
) -> dict[str, TableCounts]: ...  # keys "stg.bpi_case", "stg.bpi_event"
def main(argv: Sequence[str] | None = None) -> int: ...


# --file (default data/raw/bpi2019/BPI_Challenge_2019.xes) --batch-size; calls land.verify first,
# writes ops.load_run (step stage_xes), prints format_counts and peak RSS (resource.getrusage, MiB).
```

### 4.4 Tests

Fixture `loader/tests/fixtures/bpi_mini.xes` (hand-written, < 80 lines): 3 traces.
`4500000001_00010` (companyID_0000, vendorID_0001, 5 events: two share one timestamp, one dated
`1948-01-26T23:59:00.000+01:00`); `4500000001_00020` (same PO, one event dated 2020-04-01, one event
with no `User`); `4500000002_00010` (companyID_0001, user `batch_00`, one `list` attribute, timestamp
without zone). Totals: 3 cases, 11 events, 2 distinct `(company, purchasing_document)`.

- `loader/tests/test_stage_xes.py`: `test_iter_traces_counts`, `test_event_ids_positional`
  (`4500000001_00010.0001` … `.0005`), `test_ts_raw_kept_verbatim`, `test_naive_timestamp_is_utc`,
  `test_missing_user_is_null`, `test_list_attribute_kept`, `test_bool_parse`, `test_net_worth_unparsable_kept_raw`,
  `test_row_hash_stable_and_excludes_dq_columns`, `test_missing_case_id_raises`,
  `test_iterparse_clears_elements` (after iterating, `root` has no children),
  `test_batches_hold_whole_traces` (batch_size=2 → 3 batches, no trace split).
- `tests/smoke/test_stage_xes_live.py`: on the fixture: `test_stage_then_restage_is_noop` (second run all
  `inserted == updated == 0`, `unchanged == 3/11`), `test_changed_value_updates_one_row` (edit one event's
  `User` in a tmp copy → `updated == 1` on `stg.bpi_event`, `ts_quality` of that row kept);
  marked `gate3` and skipped unless `CT_BPI_FULL=1`: `test_gate3_g31_counts` (1,595,923 events; 251,734
  distinct `case_id`; 76,349 distinct `(company, purchasing_document)`; 1,975 distinct `vendor`; 628
  distinct `user_code`; 42 distinct `activity`), `test_gate3_peak_rss_under_1gib` (measured profile 76 MB).

## 5. Task 3.7 — DQ flags (`ct_loader/dq_bpi.py`, one section in `ct_dataplane/dq.py`)

Flags only; no source value changes (CLAUDE.md "keep the dirt"; ADR-13 item 6).

- One value per event, precedence `PRE_2018` > `FUTURE` > `TIED` > `OK`. `tie_group` is set whenever the
  event shares its timestamp with another in the same group, whatever its `ts_quality`.
- `PRE_2018`: `occurred_at < '2018-01-01T00:00:00Z'`.
- `FUTURE`: `occurred_at >= future_after`. **Decision within the plan:** for BPI `future_after =
  2020-01-01T00:00:00Z` (G3.4 "after 2019": the log was extracted in early 2019, so 2020 dates are
  future relative to the source); for the simulated log it is the load day (ADR-13 item 6). ADR-17
  records this refinement of ADR-13.
- Tie group: BPI = same `case_id` and `occurred_at`, `tie_group = case_id || '@' || <UTC ISO with µs>Z`.
  Simulated log = same object and `occurred_at` through `stg.sim_e2o`; an event tied on several objects
  takes the smallest `object_id || '@' || ts`.
- SQL (BPI; the sim variant replaces the window by a join to `stg.sim_e2o`):

```sql
WITH s AS (
    SELECT event_id, case_id, occurred_at,
           count(*) OVER (PARTITION BY case_id, occurred_at) AS n
    FROM stg.bpi_event
), c AS (
    SELECT event_id,
           CASE WHEN occurred_at < timestamptz '2018-01-01 00:00:00+00' THEN 'PRE_2018'
                WHEN occurred_at >= %(future_after)s THEN 'FUTURE'
                WHEN n > 1 THEN 'TIED' ELSE 'OK' END AS q,
           CASE WHEN n > 1 THEN case_id || '@'
                || to_char(occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END AS g
    FROM s
)
UPDATE stg.bpi_event AS e SET ts_quality = c.q, tie_group = c.g
FROM c
WHERE e.event_id = c.event_id AND (e.ts_quality, e.tie_group) IS DISTINCT FROM (c.q, c.g);
```

- `dq_bpi.py` signatures: `BPI_FUTURE_AFTER: Final = datetime(2020, 1, 1, tzinfo=UTC)`;
  `def flag_sql(table: Literal["bpi_event", "sim_event"]) -> str`;
  `def apply(conn, *, table, future_after: datetime) -> TableCounts` (updated = rowcount; unchanged =
  rows − updated); `def summary(conn, table) -> dict[str, int]` (count per `ts_quality`, plus `tie_groups`);
  `def main(argv) -> int` (`--table bpi_event|sim_event`, `--future-after`; writes `ops.load_run`, step
  `dq_bpi`). `make stage` runs it right after each stager.
- `dq.py` (dataplane, read-only, owner login as today): add `@dataclass(frozen=True) class TsSummary:
  table: str; per_quality: tuple[tuple[str, int], ...]; tie_groups: int; pre_2018_samples:
  tuple[tuple[str, str, str], ...]` (up to 20 `(event_id, activity, ts_raw)` ordered by `(occurred_at,
  event_id)`), and `@dataclass(frozen=True) class ReuseSummary: object_type: str; ids_reused: int` (IDs of
  the simulated log created by more than one event: Invoice via `Receive Invoice`, Goods Receipt via
  `Receive Goods`, Payment via `Make Payment`, Purchase Order via `Create PO%`). `DqReport` gains
  `ts_summaries: tuple[TsSummary, ...] = ()` and `reuse: tuple[ReuseSummary, ...] = ()`; `load_input`
  fills them when the tables exist and are not empty; `render_html` adds the sections "Event timestamps
  (typed stg)" and "Simulated log: reused IDs"; `headline` adds one line per summary. `NOT_CHECKED`
  keeps the value-mismatch line until 3.6 replaces it. `dq_report.py` needs no change beyond what
  `load_input` returns; touch it only if a new argument is needed.
- Tests: `loader/tests/test_dq_bpi.py`: `test_flag_sql_precedence_text`, `test_bpi_future_after_constant`.
  `dataplane/tests/test_dq.py` (new cases only): `test_render_ts_section`, `test_render_reuse_section`,
  `test_empty_summaries_render_nothing`. `tests/smoke/test_dq_bpi_live.py` (on the staged fixture):
  `test_fixture_flags` (1 `PRE_2018`, 1 `FUTURE`, 2 `TIED` in one group), `test_apply_twice_second_updates_0`,
  `test_source_columns_unchanged` (`md5(string_agg(event_id||ts_raw||activity||coalesce(user_code,'')||_row_hash, ','
  ORDER BY event_id))` equal before and after), `test_sim_reuse_counts` (after 3.5 staged the full sim
  file: Invoice 41, Goods Receipt 40, Payment 41, Purchase Order 30); `gate3`-marked with `CT_BPI_FULL=1`:
  `test_gate3_g34_flag_counts` (`PRE_2018` = 318 of which 10 in 1948, `FUTURE` = 2 [M]; `TIED` count
  equals an independent count: events whose `(case_id, occurred_at)` occurs more than once, minus those
  flagged `PRE_2018` or `FUTURE`; it must be ≥ 209,589 − 320; the number is recorded in RUNBOOK).
- Tie definition note: MEASUREMENTS counts groups on (case, timestamp, activity); this spec flags on
  (case, timestamp), as `dq.py` already does for XES payloads, so a same-time pair of different
  activities is also flagged. The report shows both numbers.

## 6. Task 3.5 — Simulated P2P log (`ct_loader/sim_p2p.py`)

Source `data/raw/ocel_sim/02_p2p.xml` (landed as `ocel_sim`). Key source `sim`. All events are dated
2024 [M]: `FUTURE` uses the load day (§5), so they are `OK`; they are never projected to ERPNext
(G3.10 window), which is the sampler's concern (3.17), not this task's.

### 6.1 Facts of the file (recomputed 13 Dec 2026; the tests assert them)

4,493 objects (PR 1,000, PO 870, Goods Receipt 858, Invoice 858, Payment 857, Supplier 50); 8,300 events;
16,827 event-object relationships, all with qualifier `None`; no object-to-object relations; 75 distinct
users. Object ids collide: 900 orders were created but only 870 PO ids exist (30 PO ids created twice,
and those 30 have two suppliers), 41 invoice ids, 40 goods-receipt ids and 41 payment ids are reused.
Distinct (invoice, order) pairs from `Receive Invoice` = 900; (goods receipt, order) pairs from
`Receive Goods` = 900. `Make Payment` links Invoice, Payment and Supplier but **no order**.
701 requisitions appear in more than one `Create PO%` event.

### 6.2 Staging

`iterparse` over the file; `stg.sim_object` (attrs = `{name: text}` from `<attributes>`; the
`time="1970-…"` attribute is ignored), `stg.sim_event` (`event_no = int(id[1:])`, `user_code`,
`cost_center`, `location` from the attributes of those names, all attributes also in `attrs`),
`stg.sim_e2o` (`ordinal` = position in `<objects>`). Same `merge` pattern as 4.2 (one batch).
Then `dq_bpi.apply(conn, table="sim_event", future_after=<load day 00:00Z>)`.

### 6.3 Ontology rows (all `_src_system = 'sim'`, `org_id = ORG_ID`)

Natural keys use `.` between parts, so `make_key` keeps them; `_src_record_id` = the natural part.

| ont table | Key (natural) | Columns |
| --- | --- | --- |
| supplier (50) | `sup.sim.<Supplier id>` | vendor_code = id; name = `supplier_name`; rating = `supplier_rating`; payment_terms = `terms`; blocked_for_invoices = false |
| employee (75) | `emp.sim.<user>` | user_code; is_system_actor = false |
| purchase_requisition (1,000) | `pr.sim.<PR id>` | created_at = earliest `Create PR` time; total_amount_eur, priority, department from attrs; status = REJECTED if a `Reject PR` event, else APPROVED if `Approve PR`, else CREATED; purchase_order_id = order of the earliest `Create PO%` event listing the PR (by `(occurred_at, event_no)`); po_item_id NULL. Every PR–order pair stays queryable through `event_object` |
| purchase_order (870) | `po.sim.<PO id>` | document_no = id; company = `'sim'`; doc_type = `'sim'`; status = APPROVED if an `Approve PO` event, else PENDING_APPROVAL; grand_total_eur = round(`total_amount`, 2); order_date = `order_date` date; supplier_id = supplier of the earliest `Send PO to Supplier` event for the order; created_by_id / approved_by_id = user of the earliest `Create PO%` / `Approve PO` event |
| po_item (870) | `poi.sim.<PO id>` (one derived item per order, §6 of ONTOLOGY_REQUIREMENTS) | flow_type = THREE_WAY_INV_AFTER_GR (assumption: goods precede invoices in the log); net_value_eur = order total; purchase_order_id |
| goods_receipt (900) | `gr.sim.<GRN id>.<PO id>` from each `Receive Goods` pair | posted_at = `receipt_date`; condition; po_item_id = `poi.sim.<PO id>` |
| invoice (900) | `inv.sim.<Invoice id>.<PO id>` from each `Receive Invoice` pair | supplier_invoice_no = `invoice_number`; amount_eur = round(`amount`, 2); posted_at = earliest `Receive Invoice` time of the pair; due_date = `due_date` date; status = PAID with outstanding 0 if any payment row points to it, else SUBMITTED with outstanding = amount; is_return = false; on_hold = false; supplier_id = the order's supplier_id |
| payment (900) | `pay.sim.<Payment id>.<Invoice id>.<PO id>` per `Make Payment` event | order = the order of the latest `Receive Invoice` event of that invoice id at or before the payment event (by `(occurred_at, event_no)`); cleared_at = `payment_date`; amount_eur, payment_method; invoice_id |
| process_event (8,300) | `evt.sim.<event id>` | activity = event type; occurred_at = recorded_at = time; ts_quality, cost_center from stg; performed_by_id = `emp.sim.<user>` |
| event_object | (event, object key, qualifier) | per e2o row: PR → `pr…` `requisition`; PO → `po…` `order` **and** `poi…` `item`; Supplier → `sup…` `supplier`; GRN → its (GRN, order-in-event) key `goods_receipt`; Invoice → (invoice, order-in-event, or the payment rule when the event has no order) `invoice`; Payment → its key `payment` |
| exception (83) | `exc.dq1.<invoice key>` | DQ1 for every invoice row whose invoice id has more than one order (41 ids, 83 rows): `_src_system = 'ct'`, `_src_record_id = 'DQ1.<invoice key>'`, rule_version `loader-1`, status OPEN, severity MEDIUM, subject_key = invoice key, value_at_risk_eur = amount, invoice_id. Inserted with `ON CONFLICT (id) DO NOTHING` (Phase 4 owns its status later) |

The payment rule resolves all 900 payments (83 of them pay a reused invoice id) to 900 distinct keys.
The simulated log has no currency: amounts go to the EUR columns as-is (ONTOLOGY_REQUIREMENTS §2).
Catalog classes stay those of 0006 (one class per property): `invoice.supplier_invoice_no` stays
`synthetic` and `invoice.due_date` `derived` even though the simulated values are observed; 0008
records both sources in `source_field` (§7.6).

### 6.4 Signatures

```python
@dataclass(frozen=True)
class SimLog:
    objects: tuple[SimObject, ...]
    events: tuple[SimEvent, ...]
    e2o: tuple[SimE2O, ...]


def parse(path: Path) -> SimLog: ...
def stage(conn, log: SimLog, *, load_id: str, loaded_at: datetime) -> dict[str, TableCounts]: ...
def build(conn, *, load_id: str, loaded_at: datetime) -> dict[str, TableCounts]:
    ...
    # per table: one set-based SELECT from stg.sim_* (constants SIM_SQL[table]), Python ont_hash,
    # copy_rows to a temp table, merge(compare=("_ont_hash", <link columns>)); event_object by one
    # INSERT ... SELECT ... ON CONFLICT DO NOTHING; order: organization, supplier, employee,
    # purchase_order, po_item, purchase_requisition, goods_receipt, invoice, payment, process_event,
    # event_object, exception.


@dataclass(frozen=True)
class ExerciseAnswers:
    orders: int
    ok: int
    hold: int
    po3411_ok: bool
    po3411_supplier: str
    mismatch_events: int
    mismatch_orders: int
    mismatch_and_held: int
    held_two_invoices: int
    reused_invoice_numbers: int
    held_touching_reused: int
    held_with_neither: int
    held_paid: int
    payment_links: int
    late_payments: int
    min_days_early: int
    max_days_early: int
    rating: dict[str, tuple[int, int]]  # rating -> (held send events, send events)
    dq1_rows: int
    dq1_invoice_numbers: int


def answers(conn) -> ExerciseAnswers: ...  # SQL over ont only (constants EX_SQL[...])
def main(argv: Sequence[str] | None = None) -> int:
    ...
    # land.verify -> parse -> stage -> dq -> build -> answers; ops.load_run step sim_p2p; prints counts and answers
```

Answer definitions (SQL over `ont`, `_src_system = 'sim'`): an order is **HOLD** when
`abs(sum(invoice.amount_eur over its po_item) − purchase_order.grand_total_eur) > 1`, else OK (the
document's ±1; D9 does not change the exercise). Mismatch events: `process_event.activity = 'Three-way
Match - Mismatch Found'`, orders through `event_object` qualifier `order`. Reused invoice numbers:
`supplier_invoice_no` on more than one invoice row. Paid: a payment row reaches the order through
invoice → po_item. Days early: `due_date − cleared_at::date` (date arithmetic; the document's 16–33 is
measured on timestamps, so the date form may read 34 at the top). Rating: per `Send PO to Supplier`
event, the supplier's rating and whether the event's order is HOLD.

### 6.5 Tests

- `loader/tests/test_sim_p2p.py` on `loader/tests/fixtures/sim_mini.xml` (hand-written: 2 suppliers, 3
  orders where PO2 is created twice with two suppliers, one invoice id used by PO1 and PO3, one order with
  two invoices, one payment whose invoice is reused): `test_parse_counts`, `test_attrs_kept_verbatim`,
  `test_payment_resolves_to_latest_receive_invoice`, `test_po_supplier_is_earliest_send`,
  `test_invoice_keys_per_order`, `test_one_item_per_order`, `test_dq1_rows_for_reused_ids_only`,
  `test_event_object_po_gives_order_and_item`, `test_hold_rule_tolerance_1` (difference 1.00 → OK, 1.01 → HOLD).
- `tests/smoke/test_sim_p2p_live.py` (full file; `gate3` marker): `test_gate3_g37_loaded` (stg 4,493 / 8,300
  / 16,827; ont sim: supplier 50, employee 75, PR 1,000, PO 870, po_item 870, GR 900, invoice 900,
  payment 900, process_event 8,300; every event has ≥ 1 event_object row); `test_gate3_g37_hold` (870 / 803
  / 67; PO3411 OK, supplier `sup.sim.Supplier14`); `test_gate3_g37_exercise1` (77 events on 77 orders, 8 of
  them held; 30 held orders with two invoices; 41 reused invoice numbers; 44 held orders touch one; 0
  held orders with neither; 67 held orders paid); `test_gate3_g37_exercise2` (900 payment links, 0 late,
  min ≥ 16, max ≤ 34); `test_gate3_g37_exercise4` (A 20/223, B 43/388, C 34/289);
  `test_gate3_g37_dq1` (83 rows, 41 invoice numbers, all `rule_id = 'DQ1'`, each with `invoice_id`);
  `test_rerun_is_noop` (second `main` run: every table inserted = updated = 0).

## 7. Task 3.8 — Ontology builder (`ct_loader/build_ont/`, `0008_ont_catalog_bpi.sql`)

### 7.1 Ownership of columns (why a re-run never undoes later steps)

Each `ont` column is set by exactly one step. The builder sets the observed and derived BPI columns.
Columns set later (3.9 synth, 3.15 plant, 3.19 projection) are **carried**: the builder's SELECT reads
them from the existing `ont` row (`LEFT JOIN ont.<table> AS cur ON cur.id = <key>`) and puts them back
unchanged, so the computed `_ont_hash` equals the stored one and `merge` changes nothing.

| Table | Carried columns (BPI rows) |
| --- | --- |
| supplier | contact_email, risk_score, legal_entity_id, rating, payment_terms |
| employee | approval_limit_eur |
| purchase_order | approved_by_id, erp_name |
| po_item | quantity, unit_price_eur, promised_date |
| purchase_requisition | total_amount_eur, priority, department |
| goods_receipt | quantity, erp_name, condition |
| invoice | supplier_invoice_no, due_date, erp_name, on_hold, hold_comment |
| payment | payment_method |

### 7.2 Mechanics (set-based; Python only hashes)

1. Session start: `SET work_mem = '256MB'`; build the context temp tables (`ON COMMIT PRESERVE ROWS`)
   from §7.4 with `CREATE TEMP TABLE … AS SELECT …`, then `ANALYZE` each.
2. Per table, in `TABLE_ORDER` = organization, supplier, employee, material, purchase_order, po_item,
   purchase_requisition, goods_receipt, invoice, payment, process_event, event_object — one transaction
   with `SET LOCAL synchronous_commit = off` (the step is re-runnable):
   - a server-side named cursor runs `SELECT_SQL[table]` (all joins and aggregates in SQL, final column
     values, ordered by `id`), `itersize = 50_000`;
   - Python adds `_ont_hash = hash_row(TYPE[table], row)`, `_load_id`, `_loaded_at`, and streams the
     rows with `copy_rows` into `temp_like(ont.<table>)`;
   - `merge(target="ont.<table>", key=("id",), compare=("_ont_hash", *LINK_COLUMNS[table]))`;
   - `stale(scope_sql="_src_system = 'bpi'")`.
3. `event_object` has no hash: one `INSERT INTO ont.event_object … SELECT … ON CONFLICT DO NOTHING`
   inside `WITH ins AS (… RETURNING 1) SELECT count(*) FROM ins`; unchanged = candidates − inserted.
4. One `ops.load_run` row (step `build_ont`), counts per table.

Budget (to record in RUNBOOK): 1.6M `process_event` rows ≈ 1 min stream + hash, ≈ 1 min COPY + merge;
≈ 5.3M `event_object` rows ≈ 2–4 min; whole build < 15 min, peak RSS < 1 GiB (rows never held beyond
one 50k chunk). No row-by-row SQL anywhere.

### 7.3 Keys and columns (BPI, `_src_system = 'bpi'`, `org_id = ORG_ID`)

`_src_record_id` = the natural part of the key. Event ordering ties break on `event_id` (§4.2).

| ont table | Count | Key (natural) | Columns |
| --- | --- | --- | --- |
| supplier | 1,975 | `sup.bpi.<vendor>` | vendor_code = vendor; name = `vendor_name` of the vendor's lowest `case_id`; blocked_for_invoices = false |
| employee | 628 (20 system) | `emp.bpi.<user_code>` | user_code; is_system_actor = `user_code LIKE 'batch\_%'` |
| material | recorded | `mat.bpi.<first 16 hex of sha256(item_type ‖ '|' ‖ spend_area_text ‖ '|' ‖ sub_spend_area_text ‖ '|' ‖ spend_classification_text)>` | only for cases with a non-NULL spend_area_text; spend_area_text; item_type. `_src_record_id` = the joined text |
| purchase_order | 76,349 | `po.bpi.<company>.<purchasing_document>` | document_no, company; doc_type = `min(document_type)`; status = CANCELLED when every item has a `Delete Purchase Order Item` event, else APPROVED; grand_total_eur = sum of item net values; supplier_id = `sup.bpi.<min(vendor)>`; created_by_id and order_date (UTC date) from the earliest `Create Purchase Order Item` event of its items (else its earliest event); requested_by_id = user of the earliest `Create Purchase Requisition Item` event of its items |
| po_item | 251,734 | `poi.bpi.<case_id>` | flow_type from item_category (below); spend_area = spend_area_text; net_value_eur = round(net_worth_eur of the case's earliest `Create Purchase Order Item` event, else its earliest event, 2); purchase_order_id; material_id (NULL when no spend text) |
| purchase_requisition | recorded | `pr.bpi.<case_id>` for cases with a `Create Purchase Requisition Item` event | created_at = earliest such event; po_item_id; purchase_order_id; status CREATED |
| goods_receipt | recorded | `gr.bpi.<event_id>` per `Record Goods Receipt` | posted_at; value_eur = round(net_worth_eur, 2); po_item_id |
| invoice | recorded | `inv.bpi.<event_id>` per `Record Invoice Receipt` | amount_eur = round(net_worth_eur, 2); posted_at; status = CANCELLED when the next invoice event of the case (`Record Invoice Receipt` or `Cancel Invoice Receipt`, by `(occurred_at, event_id)`) is a cancel, else PAID when a payment points to it, else SUBMITTED; outstanding_eur = amount when SUBMITTED, else 0; is_return = false; po_item_id; supplier_id = the order's supplier |
| payment | recorded | `pay.bpi.<event_id>` per `Clear Invoice` | invoice_id = the latest non-cancelled invoice of the case at or before it, else the case's earliest non-cancelled invoice after it; no invoice in the case → no row, counted as `payment_without_invoice` in the load counts; cleared_at; amount_eur = round(net_worth_eur, 2) |
| process_event | 1,595,923 | `evt.bpi.<event_id>` | activity; occurred_at = recorded_at; ts_quality from stg; cost_center NULL; performed_by_id = `emp.bpi.<user_code>` |
| event_object | ≈ 5.3M | (event, object, qualifier) | every event: `poi` `item`, `po` `order`, `sup` `supplier`; the GR/invoice/payment event also its own object (`goods_receipt` / `invoice` / `payment`); a payment event also its invoice (`invoice`). `_src_record_id` = event_id |

Flow type map (exact strings [M]; any other value fails the build listing it):
`3-way match, invoice after GR` → THREE_WAY_INV_AFTER_GR; `3-way match, invoice before GR` →
THREE_WAY_INV_BEFORE_GR; `2-way match` → TWO_WAY; `Consignment` → CONSIGNMENT.

### 7.4 Context temp tables (`build_ont/sql.py`)

- `ctx_case(case_id, poi_key, po_key, sup_key, mat_key, net_value_eur, po_create_event, po_create_at,
  po_create_user, pr_create_at, pr_create_user, deleted boolean)`: one row per case, `DISTINCT ON
  (case_id) … ORDER BY case_id, occurred_at, event_id` over the filtered activity.
- `ctx_po(po_key, company, purchasing_document, doc_type, grand_total_eur, sup_key, created_by_user,
  order_date, requested_by_user, all_deleted boolean)`: `GROUP BY company, purchasing_document`.
- `ctx_invoice(event_id, case_id, occurred_at, cancelled boolean)`: `lead(activity) OVER (PARTITION BY
  case_id ORDER BY occurred_at, event_id)` over the two invoice activities.
- `ctx_payment(event_id, case_id, invoice_event_id)`: `LEFT JOIN LATERAL (… ORDER BY occurred_at DESC,
  event_id DESC LIMIT 1)` over `ctx_invoice WHERE NOT cancelled`, with the after-fallback.

### 7.5 Signatures

```python
# build_ont/types.py
TABLE_ORDER: Final[tuple[str, ...]]
TYPE_NAME: Final[Mapping[str, str]]  # table -> ODL type, e.g. "po_item" -> "PoItem"
COLUMNS: Final[Mapping[str, tuple[str, ...]]]  # from bridge.provenance.parse_tables(0006)
LINK_COLUMNS: Final[Mapping[str, tuple[str, ...]]]
CARRY_COLUMNS: Final[Mapping[str, tuple[str, ...]]]  # §7.1
FLOW_TYPE: Final[Mapping[str, str]]
# build_ont/sql.py
CTX_SQL: Final[tuple[str, ...]]
SELECT_SQL: Final[Mapping[str, str]]  # one per object table, BPI source
# build_ont/links.py
EVENT_OBJECT_SQL: Final[str]


def build_event_object(cur, *, load_id: str, loaded_at: datetime) -> TableCounts: ...
# build_ont/run.py
def build_table(
    cur, table: str, *, load_id: str, loaded_at: datetime, chunk: int = 50_000
) -> TableCounts: ...
def run(
    conn, *, load_id: str, loaded_at: datetime, tables: Sequence[str] = TABLE_ORDER
) -> dict[str, TableCounts]: ...
def main(argv: Sequence[str] | None = None) -> int: ...  # --tables (subset, for debugging)
```

### 7.6 `0008_ont_catalog_bpi.sql`

No new rows: 0006 already has one row per column (G3.5). 0008 is one idempotent `UPDATE ont.property AS p
SET source_field = v.source_field, transform_ref = v.transform_ref FROM (VALUES …) AS v(object_type, name,
source_field, transform_ref) WHERE p.object_type = v.object_type AND p.name = v.name`, covering every
column the builder or 3.5 writes. `source_field` lists each source as `<source>:<field>` joined by
`; `, e.g. `supplier.vendor_code` = `bpi:Vendor; sim:Supplier.id`, `invoice.supplier_invoice_no` =
`sim:Invoice.invoice_number`, `po_item.net_value_eur` = `bpi:Cumulative net worth (EUR)@Create Purchase
Order Item; sim:Purchase Order.total_amount`. Derived columns get `transform_ref =
'ct_loader.build_ont.sql:SELECT_SQL[<table>]'` (or `ct_loader.sim_p2p:SIM_SQL[<table>]`); `_ont_hash`
keeps `ct_dataplane.bridge.ont_hash`. One class change, within the plan's "catalog rows for every
column": `supplier.name` becomes `observed` (it is the BPI `Name` and the simulated `supplier_name`;
no step synthesises it). Task 3.13 regenerates `provenance.yaml` from 0006 + 0008 (the generator
currently reads 0006 only).

### 7.7 Tests

- `loader/tests/test_build_ont_types.py`: `test_columns_match_0006`, `test_carry_and_link_columns_exist`,
  `test_hash_row_equals_ont_hash`, `test_hash_row_ignores_links_and_bookkeeping`, `test_flow_type_map`,
  `test_unknown_flow_type_fails`.
- `loader/tests/test_build_ont_sql.py`: every `SELECT_SQL` selects exactly `COLUMNS[table]` minus
  `_ont_hash`, `_load_id`, `_loaded_at` (parse the select list); every SQL orders by `id`; no SQL
  contains `%s` formatting of values; `CTX_SQL` orders ties by `event_id`.
- `loader/tests/fixtures/bpi_build.xes` (owned by 3.8): 2 POs in companyID_0000 (PO A: 2 items; PO B:
  1 item with `Delete Purchase Order Item`), activities covering create PR item, create PO item, record
  GR, record invoice, cancel invoice, a second invoice, clear invoice, a clear invoice on an item with
  no invoice, a `batch_01` user, one 1948 event. The expected counts are written in the test header.
- `tests/smoke/test_build_ont_live.py` (fixture staged with `stage_xes`, then `dq_bpi`, then `run`):
  `test_counts_on_fixture`, `test_po_b_cancelled`, `test_cancelled_invoice_not_paid`,
  `test_payment_without_invoice_counted`, `test_every_event_has_event_object`,
  `test_provenance_columns_not_null` (G3.5 part), `test_rerun_is_noop` (G3.8 build part),
  `test_carried_column_survives_rerun` (set `po_item.quantity` by hand, re-run: updated 0, value kept),
  `test_source_change_updates_only_that_row`; `gate3` with `CT_BPI_FULL=1`: `test_gate3_g33_counts`
  (process_event 1,595,923; po_item 251,734; purchase_order 76,349; employee 628 with 20
  `is_system_actor`; supplier 1,975; 0 events without event_object), `test_gate3_g34_ont_equals_stg`
  (per `ts_quality` counts equal stg; 318 / 2), `test_gate3_g35_catalog` (every ont column has exactly
  one `ont.property` row with `source_field` set for every builder column), `test_gate3_g38_rerun_noop`
  (every table inserted = updated = 0), `test_gate3_build_time_recorded`.

## 8. Open points

- No owner decision needed: the amendments above (628 employees, 318 + 2 out-of-range events, tie
  flagging on (case, timestamp), BPI `FUTURE` = after 2019, `supplier.name` observed, `ct_loader` role)
  stay inside the approved plan and go into ADR-17 (task 3.24).
- For 3.6 (not in this spec): stream `BPIC19.jsonocel` from the landed zip; the OCEL `Resource` gap
  (627 vs 628) is an explained difference in the cross-check, not an error.

