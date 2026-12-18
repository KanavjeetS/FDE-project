# Phase 3 — Projection spec: tasks 3.9, 3.14–3.20

Written by Opus on 13 Dec 2026 for Haiku 5.5 (failing tests first, then code) and Sonnet (scripts,
Makefile, compose). Builds on `PHASE_3_SPEC_LOADER.md` (tables of 0007, `db.py`, `runlog.py`,
`upsert.py` incl. `merge`, `hash_row`, `ORG_ID`, `land.verify`) and `PHASE_3_SPEC_FORK.md` (patch 4b:
`deleteObject`, `deleteLink`, `replaceExisting`). Sources: `PHASE_3_PLAN.md` (approved), kit DESIGN
§4/§5/§6/§10/§14 and skill `erpnext-writeback`, `ONTOLOGY_REQUIREMENTS.md` (binding),
`PHASE_3_MEASUREMENTS.md` ([M]), and a read of `erpnext/`, `loader/probe/probe_50.py`, `infra/`,
`dataplane/src/ct_dataplane/bridge/*`, migrations 0001–0007 and the GLEIF zip headers (13 Dec 2026).

## 0. Owner decisions applied, and rules for every task

| # | Decision (13 Dec 2026) | Where it lands |
| --- | --- | --- |
| O1 | Three-way match tolerance **T = €1.00 absolute**, a setting; overrides DESIGN §6 (2% / €50). A gap fires iff `abs(gap) > T` (1.00 does not fire, 1.01 does) | `packs/p2p/settings.json` (§2.2); planter sizes every R1/R6 case and control from T (§4) |
| O2 | Rebuildable local data may be deleted and reloaded after a backup | fixture removal (§6.5), learner-site restore (§9) |
| O3 | Local ERPNext test users and API keys may be generated and written to `.env`, never displayed | §9.3 (`env_set.py`) |
| O4 | Private repo `KanavjeetS/ct-trainer` approved; nothing is pushed now | `trainer/` is a local git repo with **no remote** until the owner says so (§3.4) |
| O5 | D: has 53 GB free; stop below 15 GB | `ct_loader.diskguard.require_free(path, 15)` before synth, project, snapshot (§2.3) |
| O6 | ERPNext v16.61.0; a fresh site has no setup fixtures (no `Transit` warehouse type, no `All Supplier Groups`) | bootstrap installs the ERPNext setup fixtures first (§7.2) |
| O7 | Projection by `bench execute` is the one exception to "ERPNext writes only through `actions/`" | §8; ADR-17 |

Rules (in addition to loader spec §0, which all apply: `make_key`, `hash_row`/`ont_hash` only,
Decimal money, UTC, order `(occurred_at, event_id)`, counts `inserted/updated/unchanged`, one
`ops.load_run` row per run, `ct_app` + `SET ROLE`):

1. **Randomness.** No `random`, no numpy, no `uuid4`, no wall clock in anything stored or hashed.
   Every draw is `draw(seed, generator, version, key, slot) = int.from_bytes(sha256(f"{seed}|{generator}|{version}|{key}|{slot}".encode()).digest()[:8], "big") / 2**64`
   (`ct_loader.synth.common.draw`; the planter imports the same function). A row's values depend
   only on its own key, so output does not depend on row order, batch size or which other rows exist.
2. **Seeds.** `CT_SYNTH_SEED` (learner `.env`, created by `make env`), `CT_SAMPLE_SEED` (default
   `20261213`, D13), `CT_PLANT_SEED_PUBLIC` and `CT_PLANT_SEED_HIDDEN` (**`trainer/.env` only**). A
   seed is never printed, logged, stored in a table or committed; only
   `seed_fingerprint = sha256(b"ct-seed|" + seed)[:16]` is stored.
3. **Versions.** Each generator, the planter and the sampler have `VERSION: Final = "1"`; any change
   to an algorithm bumps it (the version is inside every draw).
4. **Pipeline order** (`make seed`, task 3.21): `land → stage → dq → sim → build-ont → synth → plant →
   sample → bridge → project → snapshot`. A re-run of a step with the same inputs reports 0
   inserted/updated. A re-run of `build-ont` or `synth` **reverts planted values** (they are ordinary
   values in `ont`, §4.5), so `make seed` always runs `synth` and `plant` after `build-ont`; the
   chain's end state (per-table content hash, §2.6) is equal across runs. Amendment to G3.8 for ADR-17.
5. **Secrets.** No secret on a command line, in a log, a report or an exception message; the
   MariaDB root password is passed to containers with `docker compose exec -e NAME` (value from the
   host environment, not the argument list) and expanded inside the container.
6. **Disk.** `require_free(path, min_gb=15)` raises `DiskError("D: free space below 15 GB")` before
   `synth`, `project`, `snapshot`, `reset-learner`; shell scripts use the same threshold with `df -BG`.

## 1. Work split (files are disjoint inside a wave; tests named per file)

| Wave | Agent | Task | Owns (only these files) | Tests (only these) |
| --- | --- | --- | --- | --- |
| A ‖ | A1 | 3.9 core | `infra/postgres/migrations/0010_synth.sql`, `loader/src/ct_loader/synth/__init__.py`, `synth/common.py`, `loader/src/ct_loader/diskguard.py`, `loader/src/ct_loader/settings.py`, `packs/p2p/settings.json` | `loader/tests/test_synth_common.py`, `loader/tests/test_settings.py`, `tests/smoke/test_synth_migration_live.py` |
| A ‖ | A2 | 3.14 | `infra/postgres/migrations/0009_trainer.sql`, `.gitleaks.toml`, `trainer/` skeleton (`pyproject.toml`, `.gitignore`, `README.md`, `scripts/init_env.sh`) | `tests/test_no_trainer_files.py`, `tests/smoke/test_trainer_schema_live.py` |
| A ‖ | A3 | 3.18 | `erpnext/ct_hooks/ct_hooks/projection/__init__.py`, `input.py`, `bootstrap.py`, `custom_fields.py`, `masters.py`, `erpnext/ct_hooks/tests/fixtures/input_min.jsonl`, `infra/scripts/new_site.sh`, `drop_site.sh`, `env_set.py` | `erpnext/ct_hooks/tests/test_input.py`, `infra/scripts/test_env_set.py`, `tests/smoke/test_erp_bootstrap_live.py` |
| A ‖ | A4 | 3.17 rules | `loader/src/ct_loader/window.py` | `loader/tests/test_window.py` |
| B ‖ | B1–B8 | 3.9 generators, one agent each | `synth/qty_price.py`, `promised.py`, `invoice_no.py`, `terms.py`, `authority.py`, `prices.py`, `lei.py` + `gleif.py` (B7), `email.py` | `loader/tests/test_synth_<name>.py` (+ `test_synth_gleif.py`, fixture zips under `loader/tests/fixtures/gleif/` for B7) |
| B ‖ | B9 | 3.15 model | `trainer/ct_trainer/__init__.py`, `cases.py`, `rules.py`, `db.py` | `trainer/tests/test_cases.py`, `test_rules.py` |
| C ‖ | C1 | 3.9 runner | `synth/run.py` | `loader/tests/test_synth_run.py`, `tests/smoke/test_synth_live.py` |
| C ‖ | C2 / C3 / C4 | 3.15 | `trainer/ct_trainer/select.py` / `apply.py` / `answer_key.py` + `run.py` | `trainer/tests/test_select.py` / `test_apply.py` / `test_answer_key.py`, `test_run_live.py` |
| D ‖ | D1 | 3.17 | `loader/src/ct_loader/sample.py` | `loader/tests/test_sample.py`, `tests/smoke/test_sample_live.py` |
| D ‖ | D2 | 3.16 | `dataplane/src/ct_dataplane/bridge/slice.py` (new), `reader.py`, `run.py`, `reconcile.py`, `client.py`, `batcher.py`, `mapping.py` (LinkSpec field only), `infra/scripts/remove_fixture.sh` | `dataplane/tests/test_bridge_slice.py`, `test_bridge_delete_phase.py`, `tests/smoke/test_remove_fixture_live.py` |
| D ‖ | D3 | 3.19 host | `loader/src/ct_loader/project.py` | `loader/tests/test_project.py` |
| D ‖ | D4 | 3.19 ERPNext | `erpnext/ct_hooks/ct_hooks/projection/plan.py`, `run.py`, `backfill.py` | `erpnext/ct_hooks/tests/test_plan.py`, `tests/smoke/test_projection_live.py` |
| E | E1 | 3.20 | `ct_hooks/projection/rotate.py`, `drain.py`, `infra/scripts/snapshot.sh`, `reset_learner.sh` | `erpnext/ct_hooks/tests/test_rotate.py`, `tests/smoke/test_reset_learner_live.py` |
| E | E2 | 3.21 (Sonnet) | `Makefile`, `infra/docker-compose.yml`, `.env.example`, `infra/scripts/local_env.sh`, `loader/README.md` | `make help` |

Gate 3 tests stay with task 3.22 (`tests/gate3/`); each section below ends with the assertions 3.22
must add. Change requests to tasks outside this spec are listed in §11.2 (no file here is shared).

## 2. Task 3.9 — Synthetic layer (`ct_loader/synth/`)

### 2.1 `0010_synth.sql` (A1; idempotent, header in the 0006 style)

```sql
-- Phase 3, task 3.9: synthetic layer. Two R6 price columns, the generator registry, new load-run
-- steps, and catalog classes for the columns the synthetic layer writes. Idempotent.

-- 1. R6 needs old and new unit price per Change Price event (DESIGN §2). Not in _ont_hash (ProcessEvent
--    is not bridged); task 3.13 decides whether the pack gets them (§11.2).
ALTER TABLE ont.process_event ADD COLUMN IF NOT EXISTS price_before_eur numeric(18,2);
ALTER TABLE ont.process_event ADD COLUMN IF NOT EXISTS price_after_eur  numeric(18,2);

-- 2. One row per generator per synth run.
CREATE TABLE IF NOT EXISTS stg.syn_run (
    load_id          text NOT NULL,
    generator        text NOT NULL,
    version          text NOT NULL,
    seed_fingerprint text NOT NULL,
    params           jsonb NOT NULL,      -- calibration values; never the seed
    rows_out         integer NOT NULL,
    output_sha256    text NOT NULL,
    counts           jsonb NOT NULL,      -- {table: {inserted, updated, unchanged}}
    finished_at      timestamptz NOT NULL,
    CONSTRAINT syn_run_pkey PRIMARY KEY (load_id, generator),
    CONSTRAINT syn_run_fp_check CHECK (seed_fingerprint ~ '^[0-9a-f]{16}$'),
    CONSTRAINT syn_run_sha_check CHECK (output_sha256 ~ '^[0-9a-f]{64}$')
);
REVOKE ALL ON stg.syn_run FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON stg.syn_run TO ct_loader;

-- 3. Steps of later tasks.
ALTER TABLE ops.load_run DROP CONSTRAINT IF EXISTS load_run_step_check;
ALTER TABLE ops.load_run ADD CONSTRAINT load_run_step_check CHECK (step IN ('land', 'stage_xes',
    'stage_ocel', 'dq_bpi', 'sim_p2p', 'build_ont', 'crosscheck', 'synth', 'sample', 'project',
    'snapshot', 'remove_fixture'));

-- 4. Catalog: INSERT ... ON CONFLICT in the 0006 row format (bridge.provenance.parse_catalog reads it).
INSERT INTO ont.property (object_type, name, datatype, provenance_class, source_system, source_field, transform_ref) VALUES
    ('process_event', 'price_before_eur', 'Float', 'synthetic', 'bpi', NULL, 'ct_loader.synth.prices'),
    ('process_event', 'price_after_eur', 'Float', 'synthetic', 'bpi', NULL, 'ct_loader.synth.prices'),
    ('purchase_order', 'approved_by_id', 'link:ApprovedBy', 'assigned_for_teaching', 'bpi', NULL, 'ct_loader.synth.authority'),
    ('supplier', 'payment_terms', 'String', 'synthetic', 'bpi', NULL, 'ct_loader.synth.terms'),
    ('invoice', 'due_date', 'Date', 'derived', 'bpi', NULL, 'ct_loader.synth.terms'),
    ('legal_entity', 'lei', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'legal_name', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'status', 'enum:LeiStatus', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'jurisdiction', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'reporting_exceptions', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('legal_entity', 'parent_id', 'link:ChildOf', 'assigned_for_teaching', 'synthetic', NULL, 'ct_loader.synth.lei'),
    ('email', 'message_id', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'subject', 'String', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'sent_at', 'DateTime', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'direction', 'enum:EmailDirection', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'status', 'enum:EmailStatus', 'synthetic', 'synthetic', NULL, 'ct_loader.synth.email'),
    ('email', 'supplier_id', 'link:Concerns', 'assigned_for_teaching', 'synthetic', NULL, 'ct_loader.synth.email')
ON CONFLICT (object_type, name) DO UPDATE SET datatype = EXCLUDED.datatype,
    provenance_class = EXCLUDED.provenance_class, source_system = EXCLUDED.source_system,
    transform_ref = EXCLUDED.transform_ref;          -- source_field stays 0008's
UPDATE ont.property SET source_system = 'synthetic'
WHERE object_type IN ('legal_entity', 'email') AND source_system IS DISTINCT FROM 'synthetic';
```

Class decisions (ADR-17): one class per property, chosen by the source that fills most rows
(the rule the loader spec used for `invoice.supplier_invoice_no`). Enron is not landed in Phase 3
(D1), so `ont.email` holds generated threads only; Enron mail goes to the knowledge layer later, not
to `ont.email`. `invoice.due_date` stays `derived` (documented code over `posted_at` and the
synthetic terms) and is the one listed exemption in G3.6.

### 2.2 Settings (A1)

`packs/p2p/settings.json` (committed; teaching data, not a secret):

```json
{"version": 1,
 "company": "companyID_0000",
 "cutover": "2018-11-01T00:00:00Z",
 "three_way_match": {"tolerance_eur": "1.00", "mode": "absolute"},
 "duplicate_invoice": {"amount_rel": "0.005", "window_days": 30, "trigram_min": "0.8"},
 "split_po_window_days": 7}
```

`ct_loader/settings.py`: `@dataclass(frozen=True) class RuleSettings: company: str; cutover: datetime;
tolerance_eur: Decimal; dup_amount_rel: Decimal; dup_window_days: int; dup_trigram_min: Decimal;
split_window_days: int`; `def load(path: Path = SETTINGS_PATH, env: Mapping[str, str] | None = None)
-> RuleSettings`. Env `CT_MATCH_TOLERANCE_EUR` overrides the tolerance (must match `^\d+\.\d{2}$`, else
`ValueError`). Tests: defaults read; env override; bad override refused; `cutover` is UTC-aware.

### 2.3 `synth/common.py` and `diskguard.py` (A1)

```python
SEED_ENV: Final = "CT_SYNTH_SEED"


class SynthError(RuntimeError): ...  # messages name variables, never values


def seed_from_env(
    env: Mapping[str, str],
) -> str: ...  # missing/empty -> SynthError("CT_SYNTH_SEED is not set")
def fingerprint(seed: str) -> str: ...  # sha256(b"ct-seed|" + seed)[:16]
def draw(
    seed: str, generator: str, version: str, key: str, slot: int = 0
) -> float: ...  # §0 rule 1
def pick(
    seed, generator, version, key, options: Sequence[T], slot=0
) -> T: ...  # options[int(draw * len)]
def weighted(seed, generator, version, key, weights: Sequence[tuple[T, Decimal]], slot=0) -> T:
    ...
    # cumulative in the given order; weights must sum to exactly 1 (ValueError otherwise)


def lognormal(seed, generator, version, key, median: float, sigma: float, slot=0) -> float:
    ...
    # median * exp(sigma * NormalDist().inv_cdf(min(max(u, 1e-12), 1 - 1e-12)))


def bottom_k(seed, generator, version, keys: Iterable[str], k: int) -> list[str]:
    ...
    # the k keys with the smallest draw (ties by key), returned sorted by (draw, key)


def stream(
    cur_factory, query: str, params: Mapping[str, object], itersize: int = 50_000
) -> Iterator[dict[str, object]]:
    ...
    # server-side named cursor; rows as column -> value


class OutputHash:
    def add(self, key: str, values: Mapping[str, object]) -> None: ...
    def hexdigest(self) -> str:
        ...  # sorts lines by key; line = json.dumps([key, values], sort_keys=True,
        # separators=(",", ":"), ensure_ascii=False, default=str)


def apply_updates(
    cur,
    *,
    table: str,
    columns: Sequence[str],
    rows: Iterable[tuple[str, Mapping[str, object]]],
    load_id: str,
    loaded_at: datetime,
) -> TableCounts: ...
def insert_or_update(
    cur,
    *,
    table: str,
    rows: Iterable[Mapping[str, object]],
    load_id: str,
    loaded_at: datetime,
    link_columns: Sequence[str],
) -> TableCounts: ...  # upsert.merge
def record_run(
    cur,
    *,
    load_id,
    generator,
    version,
    seed_fp,
    params,
    rows_out,
    output_sha256,
    counts,
    finished_at,
) -> None: ...


@dataclass(frozen=True)
class GenResult:
    name: str
    version: str
    counts: Mapping[str, TableCounts]
    rows_out: int
    output_sha256: str
    params: Mapping[str, object]
```

`apply_updates` sets only the given columns of existing rows. Each `rows` item is
`(id, {column: value, ..., "_ont_hash": h})` where the generator computed `h = hash_row(TYPE, full_row
with the new values)`. It copies them to `temp_like`, then:

```sql
UPDATE ont.<table> AS o SET <c = s.c ...>, _ont_hash = s._ont_hash, _load_id = %(load_id)s, _loaded_at = %(loaded_at)s
FROM <temp> AS s
WHERE o.id = s.id AND (<o.c ...>, o._ont_hash) IS DISTINCT FROM (<s.c ...>, s._ont_hash)
```

(the column list is compared as well as the hash, because some synthetic columns, the two price
columns and the link columns, are not in `_ont_hash`). Counts: updated = rowcount, unchanged =
staged − updated, inserted 0. Identifiers checked as in `upsert.py`. `diskguard.require_free(path:
Path, min_gb: int = 15) -> int` returns free GB (`shutil.disk_usage`) or raises `DiskError`.

Generator protocol (B1–B8): module constants `NAME`, `VERSION = "1"`, a **pure core** function
(listed per generator, no DB, unit-tested), the SQL it reads as constants, and
`def generate(conn, *, seed: str, load_id: str, loaded_at: datetime) -> GenResult` that streams rows
`ORDER BY id`, applies the core, writes with `apply_updates` / `insert_or_update`, feeds every output
row into one `OutputHash` (params first, as key `"_params"`). One transaction per generator.

### 2.4 Generators (B1–B8)

All write BPI rows (`_src_system = 'bpi'`) unless stated; simulated-log values are observed and
untouched. `q` = `po_item.quantity`, `p` = `po_item.unit_price_eur`.

| Agent / file | Writes | Algorithm (exact) |
| --- | --- | --- |
| B1 `qty_price.py` | `po_item.quantity`, `unit_price_eur` (**all** po_items, bpi and sim); `goods_receipt.quantity` | Core `split(net: Decimal, u: float) -> tuple[int, Decimal]`: `c = net` in cents (exact; a net with more than 2 dp is an error). `c <= 0` → `(1, net)` (counted `nonpositive`). `qmax = max(1, min(500, c // 50))` (unit price ≥ €0.50); `target = min(qmax, max(1, round(exp(u * ln(qmax)))))`; search `d = 0..50`, candidates `target − d` then `target + d` inside `[1, qmax]`; the first `q` with `c % q == 0` wins; none → `q = 1`. `p = Decimal(c // q) / 100`, so `q × p == net` exactly. GR: the BPI GR value is the *cumulative* order value, not a received amount, so quantities are split, not derived from it: `gr_split(q, n) -> list[int]` over the item's n GRs ordered by `(posted_at, id)`: `q // n` each, the first `q % n` get one more (`(5, 2) → [3, 2]`, `(1, 3) → [1, 0, 0]`); a 0-quantity GR is not projected (`nonpositive`, §5.1) |
| B2 `promised.py` | `po_item.promised_date` | Calibration SQL: per `spend_area`, median of `(first Record Goods Receipt date − first Create Purchase Order Item date)` in days over BPI three-way items with a lead of 0–365 days; areas with < 30 items and NULL areas use the global median; medians rounded to 0.1 day (stored in `params`). `base` = date of the item's earliest `Create Purchase Order Item` event, else `purchase_order.order_date`. Core `promised(base, median, u) = base + max(1, round(lognormal(median, sigma=0.6)))` days |
| B3 `invoice_no.py` | `invoice.supplier_invoice_no` | Per supplier: `fmt = pick(FORMATS)` with `FORMATS = ("INV-{n:06d}", "{yy}{n:05d}", "F{n:07d}", "{n}", "RE{yy}-{n:04d}")`; `n0 = 1000 + int(u × 90000)`. Invoices of the supplier ordered by `(posted_at, id)`; each consumes `1 + int(u_inv × 3)` numbers. **Re-posting rule:** an invoice whose previous invoice event in the same item (by `(posted_at, id)`) is a `CANCELLED` invoice reuses that number and consumes none. `yy = posted_at.year % 100`. Core `number_sequence(supplier_key, invoices: Sequence[InvoiceRef], seed) -> dict[str, str]` |
| B4 `terms.py` | `supplier.payment_terms`; `invoice.due_date` | Terms: `weighted((("NET30",.50),("NET45",.20),("NET60",.15),("NET14",.10),("NET90",.05)))`; `TERMS_DAYS = {"NET14":14,"NET30":30,"NET45":45,"NET60":60,"NET90":90}`. `due_date = posted_at (UTC date) + TERMS_DAYS[terms of invoice.supplier_id]` |
| B5 `authority.py` | `employee.approval_limit_eur`; `purchase_order.approved_by_id` | `ROLES = (("BUYER", 10_000), ("TEAM_LEAD", 50_000), ("MANAGER", 250_000), ("DIRECTOR", 1_000_000), ("EXECUTIVE", 10_000_000))`, weights `.50 .25 .15 .07 .03`, for every BPI employee with `is_system_actor = false`; `batch_*` keep NULL. Then every role must have ≥ 3 members: move the members with the smallest `draw(slot=1)` from the largest role until it holds. Approver of a BPI PO: the lowest role with `limit >= grand_total_eur`; candidates = that role's employees `!= created_by_id`, sorted by id; `pick` by the PO key; no candidate → next role up; total above every limit → NULL (counted `no_role_covers`). Authority matrix = `ROLES` (role → limit for every document type; the per-document-type dimension of DESIGN §2 is not used in v1, ADR-17) |
| B6 `prices.py` | `process_event.price_before_eur`, `price_after_eur` for BPI `Change Price` events | From `stg.bpi_event`: `prev_net` = `net_worth_eur` of the latest earlier event of the case by `(occurred_at, event_id)`, `net` = the event's own. `before = round(prev_net / q, 2)` (no previous event → `p`), `after = round(net / q, 2)`. If `after == before`: `after = round(before × (1 + d), 2)` with `d = −0.10 + 0.30 × u(slot)`, slots 0–4 until `abs(d) ≥ 0.01`, else `d = 0.05` (counted `invented`). Runs after B1 |
| B7 `lei.py`, `gleif.py` | `ont.legal_entity` rows; `supplier.legal_entity_id` | §2.5 |
| B8 `email.py` | `supplier.contact_email` (all suppliers); `ont.email` rows | `slug = re.sub("[^a-z0-9]+", "-", vendor_code.lower()).strip("-")`; `contact_email = f"ap.{slug}@{slug}.example"` (RFC 2606). Threads: `bottom_k` 300 BPI suppliers that have ≥ 1 PO; per supplier `1 + int(u × 3)` threads; per thread `1 + int(u × 3)` messages; thread PO = `pick` among the supplier's POs sorted by id; subject `pick(("PO {doc}: order confirmation", "PO {doc}: delivery date", "PO {doc}: invoice query", "PO {doc}: price update"))`, replies prefixed `"Re: "`; `sent_at = order_date 09:00Z + int(u × 20) days + m × (1 + int(u × 3)) days`; direction alternates from OUTBOUND (status SENT) to INBOUND (RECEIVED); `h16 = sha256(f"{seed}|email|{VERSION}|{supplier}|{t}|{m}")[:16]`, `message_id = f"<{h16}@ct.example>"`, key `make_key("eml", "syn", h16)`, `_src_system 'synthetic'`, `_src_record_id h16` |

### 2.5 Synthetic LEIs (B7)

- **Inputs:** the three landed GLEIF zips (`land.verify` first), read with `zipfile.ZipFile(...).open(member)`
  + `io.TextIOWrapper(encoding="utf-8", newline="")` + `csv.reader`; **nothing is extracted to disk**.
  Header columns (checked 13 Dec 2026; a missing one → `SynthError` listing it): L1 `LEI`,
  `Entity.LegalName`, `Entity.LegalJurisdiction`, `Entity.EntityStatus`, `Registration.RegistrationStatus`;
  RR `Relationship.StartNode.NodeID`, `Relationship.EndNode.NodeID`, `Relationship.RelationshipType`,
  `Relationship.RelationshipStatus`; repex `LEI`, `Exception.Category`, `Exception.Reason.1`.
- **Plan (from `ont.supplier`, bpi and sim):** stratum per supplier `weighted((("plain",.50), ("child",.20),
  ("repex",.15), ("lapsed",.10), ("retired",.05)))`. Child suppliers sorted by `(draw(slot=2), key)`
  and cut into consecutive groups of `2 + int(u × 4)` (2–5; u from the group's first key); each group
  gets one parent entity (entity key `parent|<first supplier key>`).
- **LEI:** `make_lei(seed, entity_key, attempt) -> str` = `"CTSY" + "00" + E + CC`, `E` = 12 characters of
  `sha256(f"{seed}|lei|{VERSION}|{entity_key}|{attempt}")` mapped to `[0-9A-Z]` (byte % 36), `CC` = ISO 7064
  mod 97-10 check digits (letters A=10 … Z=35; `98 − int(digits(body + "00")) % 97`, two digits).
  `lei_valid(lei)` = `int(digits(lei)) % 97 == 1`. Attempts 0, 1, 2 are computed for every entity
  before the L1 pass.
- **One pass over L1:** (a) every L1 `LEI` that equals a candidate marks it taken; (b) templates:
  `bottom_k` 20,000 L1 rows with RegistrationStatus in (ISSUED, LAPSED, RETIRED), keeping LEI,
  jurisdiction and status. Then one pass over RR marks templates that are the StartNode of an ACTIVE
  `IS_DIRECTLY_CONSOLIDATED_BY` relation (`child`), one pass over repex attaches
  `"<Exception.Category>:<Exception.Reason.1>"` to templates. Templates are classed lapsed, retired,
  repex (ISSUED with an exception), child (ISSUED with a parent), plain (ISSUED, neither). Memory is
  bounded by 20,000 templates plus the candidate set.
- **Assignment:** per stratum, entities sorted by key take that stratum's templates sorted by
  `(draw, LEI)`, cycling if there are fewer templates; parents take plain templates. Copied:
  jurisdiction, status, reporting_exceptions. Generated: `lei` (first attempt not taken; all three
  taken → `SynthError`), `legal_name = f"{ADJ} {NOUN} {FORM}"` (two fixed 40-word lists; FORM by
  jurisdiction prefix: NL "B.V.", DE "GmbH", GB "Ltd", FR "SAS", US "Inc.", else "Ltd"); a duplicate
  name gets `" " + str(n)` by key order.
- **Rows:** `id = make_key("le", "syn", lei)` (D12), `_src_system 'synthetic'`, `_src_record_id = lei`,
  `org_id = ORG_ID`, `parent_id` = the group's parent id for children; parents inserted first (FK).
  Then `supplier.legal_entity_id` with `apply_updates` (link column compared). Real LEIs and legal
  names never reach `ont`.

### 2.6 `synth/run.py` (C1)

`ORDER: Final = (qty_price, promised, invoice_no, terms, authority, prices, lei, email)`.
`SYNTH_COLUMNS: Final[Mapping[tuple[str, str], str]]` = every (table, column) written above → expected
class (`synthetic`, `assigned_for_teaching`, or `derived` for `invoice.due_date`).
`def run(conn, *, seed, load_id, loaded_at, only: Sequence[str] | None = None) -> dict[str, GenResult]`;
`def content_hash(conn, table: str) -> str` (sha256 over `id || _ont_hash` ordered by id, plus the two
price columns for `process_event`; used by G3.8 chain checks); `main(argv)`: `--only`, prints
`format_counts`, one `generator version output_sha256` line each, and the seed fingerprint; writes
`ops.load_run` (step `synth`, counts keyed `<generator>:<table>`); `require_free` first.

### 2.7 Tests (3.9)

- `test_synth_common.py`: `draw` vector (fixed inputs → fixed float, written in the test); `draw`
  differs by slot/version; `weighted` refuses weights not summing to 1; `bottom_k` order independent
  (shuffled input, same output); `OutputHash` order independent; `apply_updates` SQL text for a
  2-column update equals the expected string; bad identifier → `ValueError`; `seed_from_env` error
  message does not contain the value.
- Per generator (pure core, no DB): **B1** 10,000 cent values (fixed seed) all give `q × p == net`;
  `net 0 → (1, 0.00)`; prime cents 10,007 → `q = 1`; `p ≥ 0.50` whenever `q > 1`; `gr_split(5, 2) == [3, 2]`, `gr_split(1, 3) == [1, 0, 0]`,
  `sum(gr_split(q, n)) == q`. **B2** promised ≥ base + 1; median of 10,000 draws within 5% of the median input. **B3**
  numbers strictly increase with posted order inside a supplier; the re-posting rule reuses the
  cancelled number; format per supplier constant. **B4** weights within 2 points over 10,000
  suppliers; due = posted + days. **B5** no batch user has a limit; every approver's limit ≥ PO total;
  approver ≠ creator; ≥ 3 per role; > 10M → NULL. **B6** before/after from neighbouring net values;
  equal values → invented, `abs(d) ≥ 0.01`. **B7** `lei_valid` on 1,000 generated LEIs; a hand-checked
  vector (`make_lei` body `CTSY00000000000001` → its check digits computed in the test with an
  independent int conversion); a fixture L1 zip containing attempt 0 of one entity → attempt 1
  chosen; groups of 2–5; the tmp dir holds no extracted file after the run; missing header →
  `SynthError`. **B8** emails match `^ap\.[a-z0-9-]+@[a-z0-9-]+\.example$`; replies prefixed; ids
  pass `KEY_RE`.
- `test_synth_run.py`: `ORDER` respects B1 before B6; `SYNTH_COLUMNS` covers every column written.
- `tests/smoke/test_synth_live.py` (fixture DB after `build_ont` of `bpi_build.xes` and the sim mini
  log): `test_rerun_is_noop` (second `run`: every table updated = inserted = 0; every
  `output_sha256` equal); `test_other_seed_changes_hashes`; `test_build_ont_rerun_keeps_synth`
  (re-run `build_ont`: 0 updates, synthetic values kept); `test_qty_price_exact`; `test_catalog_classes`
  (each `SYNTH_COLUMNS` entry equals `ont.property.provenance_class`); `test_seed_not_stored`
  (`SELECT count(*) FROM stg.syn_run WHERE params::text LIKE %s` with the seed = 0, also in
  `ops.load_run.counts`).
- `tests/smoke/test_synth_migration_live.py`: 0010 applies twice; `stg.syn_run` grants; the step list.
- **3.22 (G3.6):** `count(*) FROM ont.po_item WHERE quantity IS NULL OR unit_price_eur IS NULL OR
  abs(quantity * unit_price_eur - net_value_eur) > 0.01` = 0; every `_src_system = 'synthetic'` LEI
  passes `lei_valid` and is absent from L1 (streamed set check); every `SYNTH_COLUMNS` class as listed;
  (G3.8) two `synth` runs with one seed: equal `output_sha256` per generator.

## 3. Task 3.14 — Trainer separation (D7)

### 3.1 `0009_trainer.sql` (A2)

```sql
-- Phase 3, task 3.14: schema trainer for the planted-case records (DESIGN §4, §10; D7). Idempotent.
--   ct_trainer        NOLOGIN; owns schema trainer; may change ont rows (planting), never the catalog.
--   ct_trainer_login  LOGIN; password set only by trainer/scripts/init_env.sh, never in git.
-- No other role gets any right on schema trainer. ct_app is NOT a member of ct_trainer.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_trainer') THEN CREATE ROLE ct_trainer NOLOGIN; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_trainer_login') THEN CREATE ROLE ct_trainer_login LOGIN; END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ct_trainer_login', current_database());
END $$;
ALTER ROLE ct_trainer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE ct_trainer_login LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT ct_trainer TO ct_trainer_login WITH INHERIT FALSE, SET TRUE;

CREATE SCHEMA IF NOT EXISTS trainer AUTHORIZATION ct_trainer;
REVOKE ALL ON SCHEMA trainer FROM PUBLIC;

CREATE TABLE IF NOT EXISTS trainer.plant_run (
    run_id           text NOT NULL PRIMARY KEY,            -- plant-<UTC yyyymmddThhmmssZ>
    set_name         text NOT NULL CHECK (set_name IN ('public', 'hidden')),
    command          text NOT NULL CHECK (command IN ('select', 'apply', 'revert', 'check')),
    seed_fingerprint text NOT NULL CHECK (seed_fingerprint ~ '^[0-9a-f]{16}$'),
    tolerance_eur    numeric(18,2) NOT NULL,
    database_name    text NOT NULL,
    started_at       timestamptz NOT NULL,
    finished_at      timestamptz,
    status           text NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    counts           jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE TABLE IF NOT EXISTS trainer.planted_case (
    set_name    text NOT NULL CHECK (set_name IN ('public', 'hidden')),
    case_id     text NOT NULL,                             -- e.g. P-R1-1, C-R3-2
    kind        text NOT NULL CHECK (kind IN ('planted', 'control')),
    case_group  text NOT NULL,                             -- R1..R8, DQ, X
    expected    jsonb NOT NULL,                            -- {"fire": [...], "not_fire": [...]}
    targets     jsonb NOT NULL,                            -- {"po": [...], "poi": [...], ...} keys
    time_window text NOT NULL CHECK (time_window IN ('history', 'open', 'none')),
    knowable_at timestamptz,
    case_version text NOT NULL,
    selected_by text NOT NULL REFERENCES trainer.plant_run (run_id),
    PRIMARY KEY (set_name, case_id)
);
CREATE TABLE IF NOT EXISTS trainer.planted_value (
    set_name     text NOT NULL,
    case_id      text NOT NULL,
    table_name   text NOT NULL,
    object_key   text NOT NULL,                            -- ont id, or event_id|object_key|qualifier for event_object
    column_name  text NOT NULL,                            -- '*' for an inserted row
    op           text NOT NULL CHECK (op IN ('update', 'insert')),
    value_before jsonb,                                    -- NULL for an insert
    value_after  jsonb NOT NULL,
    applied_by   text NOT NULL REFERENCES trainer.plant_run (run_id),
    PRIMARY KEY (set_name, table_name, object_key, column_name),
    FOREIGN KEY (set_name, case_id) REFERENCES trainer.planted_case (set_name, case_id)
);
ALTER TABLE trainer.plant_run OWNER TO ct_trainer;
ALTER TABLE trainer.planted_case OWNER TO ct_trainer;
ALTER TABLE trainer.planted_value OWNER TO ct_trainer;
REVOKE ALL ON trainer.plant_run, trainer.planted_case, trainer.planted_value FROM PUBLIC;

GRANT USAGE ON SCHEMA ont, stg TO ct_trainer;
GRANT SELECT ON ALL TABLES IN SCHEMA ont TO ct_trainer;
GRANT SELECT ON stg.bpi_event, stg.bpi_case TO ct_trainer;
GRANT INSERT, UPDATE, DELETE ON ont.process_event, ont.event_object, ont.invoice, ont.goods_receipt,
    ont.payment, ont.purchase_requisition, ont.purchase_order, ont.supplier TO ct_trainer;
-- DELETE is used only by `revert` for rows the planter inserted (trainer.planted_value op 'insert').
```

Planted values carry the class of the property they change: the planter never touches
`ont.property`, `_src_system`, `_load_id` or `_loaded_at` of an updated row (§4.5).

### 3.2 `.gitleaks.toml` (A2)

`[extend] useDefault = true`, plus rules: `ct-plant-seed` regex `CT_PLANT_SEED_(PUBLIC|HIDDEN)\s*=\s*\S+`;
`ct-synth-seed` regex `CT_SYNTH_SEED\s*=\s*\S{8,}`; `ct-answer-key` path `(^|/)answer_key[^/]*\.json$`;
`ct-trainer-path` path `^trainer/`. Allowlist: `.env.example` (empty values only). CI wiring is 3.21.

### 3.3 `tests/test_no_trainer_files.py` (A2)

`git ls-files` of this repo and of `platform/open-foundry` (`git -C`); fails on any path matching
`(^|/)trainer/|answer_key|plant_seed|planted_value|ct_trainer` except the allowlist
`infra/postgres/migrations/0009_trainer.sql`, `tests/test_no_trainer_files.py`,
`tests/smoke/test_trainer_schema_live.py`, `.gitleaks.toml`, `docs/**`. Also `git grep -nE` for a planting seed name
(`CT_PLANT_SEED_` followed by PUBLIC or HIDDEN) or for `CT_SYNTH_SEED`, followed by `=` and a
non-space character, finds nothing (the test in `tests/gate3/test_gate3_separation.py` holds the
exact patterns, split so that it does not match itself). ("Both repos" in G3.12 =
this repo and the public open-foundry fork; the private trainer repo holds the answer key by design.)

### 3.4 Trainer repo skeleton (A2)

`trainer/` = `git init`, branch `main`, **no remote** (O4; the owner adds
`KanavjeetS/ct-trainer` later). `pyproject.toml`: project `ct-trainer`, deps `ct-loader`, `ct-dataplane`,
`psycopg[binary]`; `[tool.uv.sources]` path sources `../loader`, `../dataplane` (editable). `.gitignore`:
`.env`, `.venv/`, `__pycache__/`, `*.pyc`. `answer_key*.json` **is committed in the trainer repo**
(private). `scripts/init_env.sh` (umask 077): creates `trainer/.env` if missing with random
`CT_PLANT_SEED_PUBLIC`, `CT_PLANT_SEED_HIDDEN` (32 hex each) and `CT_TRAINER_DB_PASSWORD` (32
alphanumeric); never overwrites a set value; sets the role password by piping
`ALTER ROLE ct_trainer_login PASSWORD '<pw>';` on stdin into `docker compose exec -T postgres psql`
with the owner login (no argument carries it); prints only `trainer/.env ready`. README: the owner must
back up `trainer/.env` (losing the seeds blocks a re-selection; selections already persisted stay
usable).

### 3.5 Tests (3.14)

`tests/smoke/test_trainer_schema_live.py`: `test_schema_owner_is_ct_trainer`;
`test_ct_app_cannot_use_trainer` (`has_schema_privilege('ct_app', 'trainer', 'USAGE')` false, and
also after `SET ROLE` to each role `ct_app` may set: `ct_loader`, `ct_bridge`, `ct_ingest`:
`SELECT 1 FROM trainer.planted_value` raises `InsufficientPrivilege`); `test_ct_app_not_member_of_ct_trainer`;
`test_trainer_login_can_insert_case` (rolled back); `test_ct_trainer_cannot_write_catalog`;
`test_migration_idempotent`. **3.22 (G3.12):** the two tests above plus §4.8.

## 4. Task 3.15 — Planter (`trainer/` repo only; D7, D8, O1)

### 4.1 Reference semantics (bind Phase 4; copied into every answer key)

`T` = `RuleSettings.tolerance_eur` (1.00). Item = `po_item`; "events of an item" = `process_event`
rows linked to it in `event_object` with qualifier `item`, ordered `(occurred_at, event id)`;
cancelled invoices are ignored everywhere.

| Rule | Fires when (strict comparisons) |
| --- | --- |
| R1 | Item flow is `THREE_WAY_*` and `abs(Σ invoice.amount_eur − Σ goods_receipt.value_eur) > T`. TWO_WAY and CONSIGNMENT are skipped |
| R2 | Three-way item, material `item_type` ≠ `Service`, and the first `Clear Invoice` or `Remove Payment Block` event is **before** the first `Record Goods Receipt` event (equal timestamps do not fire; the tie is DQ1's) |
| R3 | Two invoices with the same `supplier_id`, `abs(a − b) ≤ 0.005 × max(a, b)`, posted ≤ 30 days apart, numbers similar: `lower(trim)` equal, or digit strings equal and non-empty, or `pg_trgm` similarity of `lower(trim)` ≥ 0.8. Entity-resolved variant: same `supplier.legal_entity_id` instead of `supplier_id` |
| R4 | The earliest of (`Vendor creates invoice` events, invoice `posted_at`) is before the item's first `Create Purchase Order Item`; if that evidence event has `ts_quality ≠ OK` the item goes to DQ1 instead |
| R5 | APPROVED PO with `approved_by_id` NULL, or approver `is_system_actor`, or `grand_total_eur > approval_limit_eur`. Split: two POs of one supplier and one creator, order dates ≤ 7 days apart, each ≤ limit, sum > the approver's limit |
| R6 | A `Change Price` event after a `Change Approval for PO` event of the item, before its first GR and first invoice, with `(price_after − price_before) × quantity > T` (increases only) |
| R7 | The item has no requisition, or its requisition is `REJECTED`, or `purchase_requisition.created_at` > the item's first `Create Purchase Order Item` (BPI has no requisition approval; existing and not rejected counts as approved) |
| R8 | A payment of the invoice with `cleared_at` (UTC date) > `invoice.due_date` |
| DQ1 | An event with `ts_quality` in (`PRE_2018`, `FUTURE`, `TIED`) (loader spec §5 thresholds: before 2018-01-01, from 2020-01-01, same item and timestamp) |

### 4.2 Base eligibility and windows

A **base PO**: `_src_system = 'bpi'`, company = `RuleSettings.company`, status APPROVED, `order_date`
in [2018-01-15, 2018-10-15], 1–6 items, every item `net_value_eur > 0`, every event of every item
`ts_quality = 'OK'`, no `Delete Purchase Order Item`, `Change Price` or `Change Approval for PO` event,
`approved_by_id` not NULL, supplier with ≥ 5 BPI POs, not yet taken by an earlier case of either set.
A **clean three-way item** has exactly 1 GR, 1 non-cancelled invoice, `invoice.amount_eur =
goods_receipt.value_eur = net_value_eur`. Windows: `history` = every event of the PO before
2018-10-15; `open` = target invoice posted in [2018-09-01, 2018-10-25) and no payment of it before
the cutover (the invoice is unpaid in ERPNext, so it can be held); `none` = not projected.

### 4.3 Cases (public set; the hidden set has the same 50 cases with its own seed and disjoint POs)

`p` unit price, `q` quantity, `g` GR value, `a` invoice amount, `c` the item's first `Create Purchase
Order Item` time, `I0` the item's invoice. Inserted events get the next sequence number of the case.

| Case | Fire / not fire | Target (beyond base) | Mutation | Window |
| --- | --- | --- | --- | --- |
| P-R1-1 | R1 | clean 3-way, `g ≥ 100` | `a := round(g × 1.07, 2)`; outstanding follows when unpaid | open |
| P-R1-2 | R1 | clean 3-way | `a := g + T + 0.01` | history |
| P-R1-3 | R1 | clean 3-way, `q ≥ 2`, `p ≥ 2.00` | GR `quantity := q − 1`, `value_eur := (q − 1) × p` | open |
| C-R1-1 | not R1 | clean 3-way | `a := g + T` (gap exactly T) | history |
| C-R1-2 | not R1 | clean 3-way | `a := g − (T − 0.01)` | history |
| C-R1-3 | not R1 | CONSIGNMENT item with ≥ 1 GR, no invoice | none | history |
| P-R2-1/2/3 | R2 | `THREE_WAY_INV_BEFORE_GR`, material `Standard`, 1 GR, 1 invoice, 1 payment, clear after GR, invoice posted before `GR − 10 d` / `− 3 d` / `− 2 h` | move the `Clear Invoice` event and `payment.cleared_at` to `GR − 9 d` / `− 2 d` / `− 1 h` | history |
| C-R2-1 | not R2 | as P-R2-1 | clear `:= GR + 1 min` | history |
| C-R2-2 | not R2 | TWO_WAY item with a payment and no GR | none | history |
| P-R3-1 | R3 | TWO_WAY item, 1 invoice posted before 2018-10-01 | insert invoice `I1`: number = I0's, amount = a, posted = I0 + 5 d | history |
| P-R3-2 | R3 | same | `I1`: number = I0's + `" "`, amount a, + 12 d | history |
| P-R3-3 | R3 | same, I0 number has a letter prefix | `I1`: number = digits of I0 without leading zeros, amount `round(a × 1.003, 2)`, + 20 d | history |
| C-R3-1 | not R3 | two TWO_WAY invoices of different suppliers and different legal entities, posted ≤ 3 d apart | second amount `:=` first amount | history |
| C-R3-2 | not R3 | TWO_WAY item, I0 posted before 2018-09-01 | `I1`: amount a, number = the supplier's next number in its own format, + 45 d | history |
| C-R3-3 | not R3 | same as P-R3-1 | `I1`: number I0 + `" "`, amount `round(a × 1.05, 2)`, + 10 d | history |
| P-R4-1/2 | R4 | no `Vendor creates invoice` event, first invoice ≥ c + 3 d, c ≥ 2018-02-01 | insert `Vendor creates invoice` at c − 12 d / c − 2 d | history |
| P-R4-3 | R4 | same, 1 invoice | move `Record Invoice Receipt` + `posted_at` to c − 1 d; due date recomputed from terms (ERPNext: no PO link) | history |
| C-R4-1 | not R4 | same | insert `Vendor creates invoice` at c + 1 h | history |
| C-R4-2 | DQ1, not R4 | same | insert `Vendor creates invoice` at 1948-01-26T00:00:00Z (`PRE_2018`) | history |
| P-R5-1 | R5 | total in [L + 1,000, L + 5,000] for a role limit L (largest such L) | approver `:=` an employee of role L (≠ creator, by draw) | history |
| P-R5-2 | R5 | total in (L, L + 10] (widen to L + 100) | same | history |
| P-R5-3 | R5 | any | `approved_by_id := NULL` | history |
| C-R5-1 | not R5 | total in [L − 10, L) (widen to L − 100) | approver of role L | history |
| C-R5-2 | not R5 | two POs, one supplier, one creator, order dates 30–60 d apart, each < L and ≥ 0.8 L, sum > L | both approved by one employee of role L | history |
| P-R6-1 | R6 | no GR or invoice before c + 10 d, `p × q ≥ 100` | insert `Change Approval for PO` at c + 2 d, `Change Price` at c + 4 d with before p, after `round(p × 1.15, 2)` | history |
| P-R6-2 | R6 | same, q = 1 | after `p + T + 0.01` | history |
| P-R6-3 | R6 | same | approval c + 2 d; price c + 4 d (`p → round(p × 1.04, 2)`) and c + 6 d (`→ round(prev × 1.06, 2)`) | history |
| C-R6-1 | not R6 | as P-R6-1 | price change (+15%) at c + 2 d, approval at c + 4 d | history |
| C-R6-2 | not R6 | q = 1 | after approval, after `p + T` | history |
| C-R6-3 | not R6 | as P-R6-1 | after approval, after `round(p × 0.90, 2)` | history |
| P-R7-1 | R7 | requisition created ≥ 1 d before c | `purchase_requisition.status := 'REJECTED'` | history |
| P-R7-2/3 | R7 | same | move the `Create Purchase Requisition Item` event and `created_at` to c + 3 d / c + 1 min | history |
| C-R7-1 | not R7 | same | move to c − 1 d | history |
| P-R8-1/2/3 | R8 | 1 invoice, 1 payment, cleared date − posted date ≥ 31 d | `due_date := cleared date − 1 / − 10 / − 30 d` | history |
| C-R8-1/2 | not R8 | same | `due_date := cleared date` / `+ 1 d` | history |
| P-DQ-1 | DQ1, not R7 | item with a requisition event | requisition event and `created_at` to the same day and time in 1948 | history |
| P-DQ-2 | DQ1 | 1 invoice, no payment | `Record Invoice Receipt` + `posted_at` + 2 years (2020, `FUTURE`); due recomputed | none |
| P-DQ-3 | DQ1, not R2 | three-way, 1 GR, 1 payment after the GR | `Clear Invoice` + `cleared_at := GR time` exactly (both `TIED`) | history |
| C-DQ-1 | not DQ1 | requisition event, c ≥ 2018-01-15 | requisition event and `created_at` to 2018-01-01T00:00:00Z | history |
| C-DQ-2 | not DQ1, not R2 | a `Remove Payment Block` event after the first GR | move it to 2019-12-31T23:59:59Z | none |
| P-X-1 | R3 (entity-resolved only) | suppliers A ≠ B with different legal entities, a TWO_WAY item each | `B.legal_entity_id := A.legal_entity_id`; insert `I1` on B's item with A's I0 number and amount, A.I0 + 10 d | open |
| P-X-2 | R3, R6 | TWO_WAY item meeting P-R3-1 and P-R6-1 | P-R3-1 duplicate (+ 7 d) and P-R6-1 events (+12%) | history |
| P-X-3 | R5 (split) | two POs, one supplier, one creator, order dates ≤ 7 d apart, each < L and ≥ 0.8 L, sum > L | both approved by one employee of role L | history |

Totals: 30 planted (R1–R8 × 3, DQ × 3, cross-object × 3; D8) + 20 controls. Every new or moved time
is shifted by +1 s until no other event of the item has it (except P-DQ-3, which must tie).
`knowable_at` per case: R1 max(GR, invoice) time; R2 the new clear time; R3/X-1 `I1` posted; R4 c;
R5 the (later) PO's c; R6 the (last) price event; R7 max(c, requisition time); R8 due date + 1 day
00:00Z; DQ NULL ("at load"). An impossible selection (no candidate) stops with exit 3 naming the case.

### 4.4 Selection (`select.py`, C2)

1. Build temp tables once (session, `ON COMMIT PRESERVE ROWS`): `pl_po` (base POs with totals,
   supplier, creator, approver, c of the PO) and `pl_item` (per item: flow, q, p, net, c, material
   item_type, n_gr, gr key/time/value, n_inv, I0 key/time/amount/number/status, n_pay, pay key/time,
   due date, requisition key/time/event, has `Vendor creates invoice`, first `Remove Payment Block`).
2. `ELIGIBLE: Mapping[str, str]` = one SQL per target shape returning candidate keys; Python sorts
   candidates by `(draw(seed, "plant", VERSION, f"{set}|{case_id}|{key}"), key)` and takes the first
   whose POs are not in `taken`.
3. Order: every public case in table order, then every hidden case (hidden excludes public POs).
   Both seeds are needed for `select`; result persisted in `trainer.planted_case` (one row per set and
   case, `targets` with every key the mutation touches). A later `select` reuses persisted rows;
   `--reselect --set X` is refused while `trainer.planted_value` has rows for X.
4. Decoys: for each public case, `bottom_k(seed_public, "decoy", VERSION, base POs not taken, 3)`.

### 4.5 Mutation (`apply.py`, C3)

- `Change = Update(table, key, column, value) | Insert(table, row)`; `MUTATIONS: Mapping[str,
  Callable[[Snapshot, CaseRow, RuleSettings], list[Change]]]`, one per mutation kind in §4.3.
- **Updates** never change `_src_system`, `_src_record_id`, `_load_id`, `_loaded_at`. After all changes
  of a row, `_ont_hash = hash_row(type, full new row)`.
- **Inserts:** `_src_system 'bpi'`; `_load_id`/`_loaded_at` copied from the sibling row (the item's
  first event, or I0); new event id `f"{case_id_of_item}.{max_seq + 1:04d}"`, key
  `make_key("evt", "bpi", event_id)`, `_src_record_id = event_id`, `recorded_at = occurred_at`,
  `performed_by_id` = performer of the item's first `Record Invoice Receipt` (else of its first event);
  a new invoice: key `make_key("inv", "bpi", event_id)`, status SUBMITTED, outstanding = amount,
  `is_return/on_hold` false, `due_date = posted + terms`, `supplier_id` = the item's PO supplier, and
  `event_object` rows (`item`, `order`, `supplier`, own object `invoice`; `_src_system 'bpi'`,
  `_src_record_id = event_id`).
- **Derived consistency:** invoice `posted_at` ↔ its `Record Invoice Receipt` event; payment
  `cleared_at` ↔ `Clear Invoice` event; requisition `created_at` ↔ its event; after every change,
  `ts_quality` of all events of each touched item is recomputed by §4.1 DQ1 thresholds.
- Every change is written with its `trainer.planted_value` row in the same transaction; desired value
  equal to current → unchanged (re-run = 0 changes; `value_before` keeps the first run's value).
- `revert`: updates back to `value_before`; inserted rows deleted (`event_object` first); the
  `planted_value` rows of the set deleted; `planted_case` kept.

### 4.6 Outputs and CLI (C4)

- `trainer/answer_key.json` (public) and `trainer/answer_key_hidden.json`: `{"version": 1, "set",
  "case_version", "seed_fingerprint", "tolerance_eur", "cutover", "semantics": {rule: text of §4.1},
  "cases": [{"case_id", "kind", "group", "fire", "not_fire", "subject": {"type", "key"}, "targets",
  "time_window", "knowable_at", "requires_entity_resolution", "evidence": [{"table", "key", "column",
  "before", "after"}]}]}`, cases sorted by id, `json.dumps(sort_keys=True, indent=1)`; the file's
  SHA-256 goes into `plant_run.counts`.
- `data/work/plant_force.txt` (learner repo work dir, git-ignored): public target POs ∪ decoys, one
  key per line, sorted, no labels; `plant_force.sha256` beside it. Hidden POs are never forced (the
  hidden set lives only in the marking database).
- `python -m ct_trainer.run {select|apply|revert|check|key} --set {public|hidden} [--dsn-env NAME]
  [--reselect] [--show]`. Login `ct_trainer_login` (password from `trainer/.env`), then `SET ROLE
  ct_trainer`. `apply --set hidden` requires `--dsn-env` naming a database other than the learner
  database (`POSTGRES_DB`), else exit 2: the hidden set is applied only to the marking copy (built by
  the trainer from a dump; packaging, Phase 6). `check` evaluates §4.1 in Python (`rules.py`) on
  snapshots: every planted case fires its `fire` rules, no case fires its `not_fire` rules, and every
  planted case's pre-state (from `value_before`) did not fire its rule; prints only `planted ok=30/30
  controls ok=20/20` (keys only with `--show`). Exit 0 ok, 1 check failed, 2 usage, 3 selection impossible.

### 4.7 Tests (3.15)

- `test_cases.py`: 30 planted + 20 controls; ids unique; groups R1–R8 × 3, DQ × 3, X × 3; every
  mutation kind has a `MUTATIONS` entry; every `ELIGIBLE` name exists.
- `test_rules.py` (pure): R1 at gap 1.00 no / 1.01 yes; R1 skips TWO_WAY; R2 tie no; R3 trailing
  space yes, 5% apart no, 45 days no, other supplier no, same LEI yes (resolved variant only); R4 1948
  evidence → DQ1 not R4; R5 total = limit no, limit + 0.01 yes, NULL approver yes; R6 impact 1.00 no /
  1.01 yes, decrease no, change before approval no; R7 +1 min yes, −1 d no; R8 paid on due date no,
  +1 d yes; DQ1 2018-01-01T00:00:00Z no, 2019-12-31T23:59:59Z no.
- `test_select.py` (fixture DB): same seeds → same targets; public and hidden disjoint by PO; other
  seed → different targets; persisted selection reused; `--reselect` refused with planted values.
- `test_apply.py` (fixture DB): each mutation kind produces exactly the §4.3 values; `_load_id`,
  `_loaded_at`, `_src_system` of updated rows unchanged; inserted event id continues the sequence;
  `_ont_hash` equals `hash_row`; apply twice → second 0 changes; revert restores the pre-apply
  per-table `content_hash` (§2.6).
- `test_run_live.py`: `select`, `apply --set public`, `check` → exit 0 with 30/30 and 20/20;
  `apply --set hidden` without `--dsn-env` → exit 2; no line of stdout contains a key or a seed.

### 4.8 Separation checks (3.22, G3.12)

On the learner database after `plant`: (1) no `_load_id` value of any `ont` table is held only by
planted rows; (2) `md5` of `ont.property` equal before and after `plant`; (3) every planted column's
class equals its `ont.property` class (catalog untouched) and every planted row's `_src_system` equals
that of unplanted rows of its table; (4) `count(*) FROM trainer.planted_value WHERE set_name =
'hidden'` = 0 and no hidden `value_after` equals the learner value where it differs from
`value_before`; (5) no `ops.load_run` row mentions planting; (6) §3.3 and §3.5 pass; (7) a
`build-ont → synth → plant` re-run gives equal per-table `content_hash`; (8) public counts 30 planted
+ 20 controls present, all forced POs in `sample.jsonl`.

## 5. Task 3.17 — Sampler and window rules

### 5.1 `ct_loader/window.py` (A4; pure, shared by the sampler and the projection)

One source of truth for "which document reaches ERPNext", so the manifest (G3.10) and the projection
cannot disagree.

```python
FY_FROM: Final = datetime(2017, 1, 1, tzinfo=UTC)       # FY 2017-2019 exist in ERPNext (§7)
FY_TO: Final = datetime(2020, 1, 1, tzinfo=UTC)          # exclusive
Reason = Literal["ok", "after_cutover", "outside_fy", "bad_ts", "before_po", "nonpositive",
                 "cancelled", "parent_skipped", "overpaid"]
@dataclass(frozen=True)
class Decision: include: bool; reason: Reason; po_link: bool = True; qty: int | None = None
                rate: Decimal | None = None; amount: Decimal | None = None
def decide_po(ts: datetime, ts_quality: str, cutover: datetime) -> Decision
def decide_gr(ts, ts_quality, qty: int | None, po_date: date, po_included: bool, cutover) -> Decision
def decide_inv(ts, ts_quality, status: str, amount: Decimal, item_qty: int, po_date: date,
               po_included: bool, cutover) -> Decision
def decide_pay(ts, ts_quality, amount: Decimal, inv_included: bool, inv_ts: datetime,
               remaining: Decimal, cutover) -> Decision
def invoice_qty_rate(amount: Decimal, item_qty: int) -> tuple[int, Decimal]
```

Rules, first match wins: `ts_quality != 'OK'` → `bad_ts`; ts outside [FY_FROM, FY_TO) → `outside_fy`;
`ts >= cutover` → `after_cutover` (this is the live window: the document is still to come);
parent not included → `parent_skipped`; GR or payment dated before its parent's date → `before_po`;
qty or amount ≤ 0 → `nonpositive`; invoice `CANCELLED` → `cancelled`. An invoice whose date is
before the PO date is **included with `po_link=False`** (R4: projected without PO link, DESIGN §5).
A payment is included with `amount = min(amount, remaining)`; `remaining ≤ 0` → `overpaid`.
`invoice_qty_rate`: `(q, amount / q)` when `amount` in cents divides by q, else `(1, amount)`.
Tests (`test_window.py`): one test per reason, the first-match order, the R4 branch, the payment
allocation, both `invoice_qty_rate` branches, the cutover instant itself is `after_cutover`.

### 5.2 `ct_loader/sample.py` (D1)

- **Population:** BPI POs of `RuleSettings.company`, status ≠ CANCELLED, every item with
  `quantity` set and `net_value_eur > 0`, PO creation time (earliest `Create Purchase Order Item` of
  its items) in [2018-01-01, cutover) and `decide_po` included. **Stratum** = (dominant flow type:
  most items, ties to the smallest enum name; spend area of the PO's lowest item id, NULL →
  `UNSPECIFIED`).
- **Allocation:** `N = 1500` (`--size`; D13 fallback 500). Quotas by largest remainder on population
  shares (remainder ties by stratum key). Forced POs `F` = `data/work/plant_force.txt` (sha256 checked
  against its sidecar; missing file → exit 2 unless `--no-force`; a forced PO outside the population
  → exit 3 with the count). `picks_s = max(0, quota_s − |F ∩ s|)`; while `|F| + Σ picks > N`, take 1
  from the stratum with the largest `picks_s` (ties by key). Within a stratum, non-forced POs sorted
  by `(draw(seed, "sample", VERSION, po_key), po_key)`, first `picks_s` taken.
- **Manifest** `data/work/sample.jsonl`, one line per PO sorted by key, no "forced" marker:
  `{"po", "document_no", "flow", "spend", "items", "created_at", "expected": {"gr", "inv_po",
  "inv_no_po", "pay"}, "skipped": {"gr": {reason: n}, "inv": {...}, "pay": {...}}}` (counts from §5.1
  over the PO's `ont` rows). `data/work/sample.sha256` (file bytes). `data/work/sample_summary.json`:
  `version`, `seed_fingerprint`, `size`, `items`, `population`, per-stratum population and sample
  counts, `live_window` = {`open_pos`: POs with an item whose GR is `after_cutover` or missing in a
  three-way flow, `unpaid_invoices`: included invoices with an `after_cutover` or no payment},
  `cutover`, `company`. `ops.load_run` step `sample`.
- `def population(conn, settings) -> list[PoRow]`, `def allocate(strata: Mapping[Stratum, int], n,
  forced: Mapping[Stratum, int]) -> dict[Stratum, int]`, `def select(pop, seed, n, forced) ->
  list[PoRow]`, `def manifest(conn, pos, settings) -> list[dict]`, `def main(argv) -> int` (`--size`,
  `--seed` default env `CT_SAMPLE_SEED` or 20261213, `--no-force`). Under 1 minute.
- Tests: `test_sample.py` (pure): largest remainder sums to N; forced included; forced above a quota
  reduces other strata, total = N; same inputs → identical bytes; seed change → different set; every
  stratum share within 1 point of the population on a synthetic population of 40,000; the output has
  no key `forced`. `tests/smoke/test_sample_live.py`: two runs → equal `sample.sha256`; every forced
  PO present; expected counts equal a direct SQL count. **3.22 (G3.10 manifest part):** 1,500 lines;
  shares within 1 point; `live_window` counts > 0 (recorded in RUNBOOK).

## 6. Task 3.16 — Bridge slice, deletes and re-targets (ADR-6, patch 4b)

### 6.1 `bridge/slice.py` (new)

```python
class SliceError(RuntimeError): ...


@dataclass(frozen=True)
class Slice:
    po_keys: tuple[str, ...]  # sorted, from sample.jsonl


def load_slice(
    path: Path, sha_path: Path
) -> Slice: ...  # sha mismatch or empty -> SliceError (exit 2)


SLICE_WHERE: Final[
    Mapping[str, str]
]  # one predicate per BRIDGED_OBJECT_TABLES entry, param %(po)s only
```

| Table | Predicate (all also `AND _src_system <> 'fixture'`) |
| --- | --- |
| organization, legal_entity, supplier, employee, email | `true` (all of them: ADR-6) |
| purchase_order | `id = ANY(%(po)s)` |
| po_item | `purchase_order_id = ANY(%(po)s)` |
| material | `id IN (SELECT material_id FROM ont.po_item WHERE purchase_order_id = ANY(%(po)s))` |
| purchase_requisition, goods_receipt, invoice | `po_item_id IN (SELECT id FROM ont.po_item WHERE purchase_order_id = ANY(%(po)s))` |
| payment | `invoice_id IN (SELECT id FROM ont.invoice WHERE po_item_id IN (<items>))` |
| exception | every non-NULL link (`invoice_id`, `po_item_id`, `purchase_order_id`, `supplier_id`) inside the slice, and at least one set |
| action | `invoice_id`, `purchase_order_id`, `exception_id` each NULL or inside the slice |

The reader's snapshot is READ ONLY, so the keys travel as one `text[]` parameter (no temp table).
A link whose target id is not in the slice set of its target type is dropped and counted
`links_outside_slice` (printed; expected 0).

### 6.2 Changes to existing files

- `reader.py`: `OntReader(conn, page_size, slice: Slice | None)`; `_page` adds `AND (<SLICE_WHERE>)`
  with `{"po": list(slice.po_keys)}`; `open(values, page_size, slice)`. `slice=None` only with
  `--no-slice` (prints `warning: bridging the whole ont`).
- `mapping.py`: `LinkSpec` gains `many_to_one: bool = True`; `RequisitionFor` sets `False`. `link_op`
  adds `"replaceExisting": true` when `many_to_one` (a re-target is then never a 409; same key →
  unchanged).
- `batcher.py`: `DELETE_PHASE: Final = "delete"`; same envelope and limits.
- `client.py`: `Counts` gains `deleted`, and links gain `replaced`, `cascaded`; `_parse_result` reads
  them by key, absent → 0.
- `run.py`: after link upserts, **delete phase**: (a) per `LinkSpec`, live open-foundry pairs
  (`PgOfRows.pairs`) minus slice pairs, whose `from` object stays live → `deleteLink` with `from`/`to`;
  (b) per type, live open-foundry ids (`PgOfRows.objects(type, ())`, not deleted) minus slice ids →
  `deleteObject` (ids sorted; cascades remove their links). Guard: if a type would lose > 50% of its
  live rows and > 100 rows, exit 2 unless `--allow-mass-delete` (needed once, for the fixture
  removal run). Then tuples converge (revokes the org tuples of deleted objects), then reconcile.
  Output adds `bridge deletes: objects=<n> links=<n> cascaded=<n> replaced=<n>
  outside_slice=<n>`. New flags `--slice PATH` (default `data/work/sample.jsonl`), `--no-slice`,
  `--allow-mass-delete`. A refused delete batch → exit 3.
- `reconcile.py`: uses the slice reader, so a live open-foundry row outside the slice counts as
  `orphaned` (not clean) until the delete phase removes it.

### 6.3 Fixture removal from `ont` (`infra/scripts/remove_fixture.sh`, O2)

Refuses without `CONFIRM=yes`; `df` guard; creates `data/work/backups/fixture-<UTC ts>/`; per `ont`
table `\copy (SELECT * FROM ont.<t> WHERE _src_system = 'fixture') TO STDOUT WITH CSV HEADER`
(owner login inside the postgres container) plus `external_id` rows of fixture keys; `pg_dump -Fc`
of the open-foundry database; `SHA256SUMS` of every file. Then one transaction: delete
`event_object` and `external_id` rows of fixture keys, then tables children first (audit_record,
action, exception, payment, invoice, goods_receipt, purchase_requisition, po_item, purchase_order,
email, process_event, material, employee, supplier, legal_entity, then fixture-only organization
rows). Writes `ops.load_run` (step `remove_fixture`, counts). Prints counts only. The header documents
the restore (`\copy ... FROM` in reverse order). `make gate2` re-loads the fixture, so the RUNBOOK
order is: `gate2` → `remove-fixture` → `bridge` → `gate3` (ADR-17).

### 6.4 Tests (3.16)

- `test_bridge_slice.py`: sha mismatch → `SliceError`; every `SLICE_WHERE` value uses only `%(po)s`
  and no string formatting; reader SQL text per table contains its predicate; a link to an id outside
  the slice is dropped and counted.
- `test_bridge_delete_phase.py` (fakes): live {a, b, c}, slice {a} → `deleteObject` b, c sorted; a live
  pair whose `from` is in the slice but not in ont any more → one `deleteLink`; foundry equal to slice
  → 0 operations; mass-delete guard → exit 2 without the flag; `RequisitionFor` ops carry no
  `replaceExisting`, `InvoiceFor` ops carry `true`; client parses the new keys and treats absent ones as 0.
- `tests/smoke/test_remove_fixture_live.py`: no `CONFIRM` → exit 2, nothing deleted; run → 0
  fixture rows in every `ont` table, `SHA256SUMS` verifies; second run deletes 0.
- **3.22 (G3.9):** reconcile clean; per type, live open-foundry count = slice count; 0 rows with
  `srcSystem = 'fixture'`; second `make bridge` → created = updated = deleted = replaced = 0;
  `tuples_extra = 0`; seconds recorded.

## 7. Task 3.18 — ERPNext bootstrap (`ct_hooks/projection/`, D11)

Runs inside the backend container: `docker compose exec -T backend bench --site <site> execute
ct_hooks.projection.<module>.run --kwargs '<json>'`. Every `run` returns a dict of counts only (bench
prints it). Every step is idempotent and reports `created / updated / unchanged`. Before coding,
check each ERPNext name below in the v16.61.0 source inside the image (`grep -rn` under
`apps/erpnext`); a name that differs is fixed in code and noted in RUNBOOK, and a settings field that
does not exist raises `BootstrapError("<Doctype>.<field> missing")` (no silent skip).

### 7.1 Sites and helper scripts (A3)

- `infra/scripts/new_site.sh SITE`: name must match `^[a-z0-9-]+\.localhost$`; exists → exit 0;
  else `bench new-site "$SITE" --db-root-username root --db-root-password "$MARIADB_ROOT_PASSWORD"
  --admin-password "$PW" --install-app erpnext --install-app ct_hooks` run through
  `docker compose exec -T -e MARIADB_ROOT_PASSWORD -e PW backend bash -c '...'` (values come from the
  script's environment, never from its arguments); `PW` is 32 random alphanumerics written to `.env`
  as `ERPNEXT_<SLUG>_ADMIN_PASSWORD` by `env_set.py` (`SLUG` = site part before `.localhost`, upper,
  `-` → `_`). Sites: `golden.localhost` (projection, marking), `learner<N>.localhost` (§9),
  `ct-scratch-<pid>.localhost` (live tests).
- `infra/scripts/drop_site.sh SITE`: refuses `golden.localhost` unless `CONFIRM=yes`; `bench
  drop-site "$SITE" --force --no-backup --db-root-password ...` (same env passing).
- `infra/scripts/env_set.py`: reads a JSON object `{NAME: value}` on stdin; sets each name in `.env`
  (creates with mode 0600, keeps every other line, replaces an existing value); `--prefix` prepends to
  every name; prints only `set: NAME1 NAME2`. Names must match `^[A-Z][A-Z0-9_]*$`.

### 7.2 `bootstrap.py` — `run(company="companyID_0000", abbr="C0", years=(2017, 2018, 2019))`

In order:

1. **Setup fixtures** (O6): if Supplier Group `All Supplier Groups` or Warehouse Type `Transit` is
   missing, call ERPNext's setup-wizard fixture installer
   (`erpnext.setup.setup_wizard.operations.install_fixtures.install(country="Netherlands")` in v16;
   verify) once; afterwards both must exist, plus Item Group `All Item Groups` and UOM `Nos`.
2. **Company** `companyID_0000`, abbr `C0`, currency EUR, country Netherlands, chart "Standard"; this
   creates accounts, `Main - C0` and warehouse `Stores - C0`.
3. **Fiscal Years** `2017`, `2018`, `2019` (calendar years), each listing the company.
4. **Defaults:** Global Defaults `default_company`, `default_currency = EUR`, `disable_rounded_total = 1`;
   System Settings `time_zone = "UTC"` (scenario times are UTC); setup marked complete
   (`Installed Application.is_setup_complete = 1` for frappe and erpnext in v16; verify).
5. **Settings** (exact values; each compared, set only when different):
   Buying Settings `po_required = "No"`, `pr_required = "No"`, `maintain_same_rate = 0`,
   `allow_multiple_items = 1`, `supp_master_name = "Supplier Name"`; Accounts Settings
   `check_supplier_invoice_uniqueness = 0` (planted duplicates must post),
   `role_allowed_to_over_bill = "System Manager"`; Stock Settings `default_warehouse = "Stores - C0"`,
   `role_allowed_to_over_deliver_receive = "System Manager"` (BPI invoice values are cumulative, so
   items are billed more than once; the projection runs as Administrator; learners never get System
   Manager, DESIGN §5). No Authorization Rule, Workflow or Email Account is created (created after
   the load, Phase 5).
6. **Groups:** Supplier Group `BPI Vendors` (parent `All Supplier Groups`); Item Group
   `BPI Material Groups` (parent `All Item Groups`).
7. **Custom fields** (`custom_fields.py`): `CUSTOM_FIELDS: Final[dict[str, list[dict]]]`:

| Doctype | Fields (all `read_only 1`, `no_copy 1`) |
| --- | --- |
| Purchase Order | `ct_scenario_ts` Datetime; `ct_source_key` Data(200) unique, indexed; `ct_action_id` Data unique |
| Purchase Receipt, Purchase Invoice, Payment Entry | `ct_scenario_ts`; `ct_source_key` (unique) |
| Purchase Order Item | `ct_source_key` (not unique; maps `poi` keys to rows) |
| Supplier, Item | `ct_source_key` (unique) |
| Communication | `ct_action_id` (unique; Phase 5 idempotency, skill `erpnext-writeback`) |

   `ensure()` compares each existing Custom Field and calls `create_custom_fields(CUSTOM_FIELDS,
   update=True)` only when one differs or is missing.
8. **Service user** `ct-service@ct.localhost` (System User; roles Purchase Manager, Accounts User,
   Stock User; enabled; no password set): the API identity of `actions/` (Phase 5). Keys are made by
   `rotate.py` (§9), never here.

### 7.3 `input.py` (pure, no frappe import; also imported by host tests)

The projection input is `data/work/projection/input.jsonl` (container path `/ct/work/projection/
input.jsonl`), written by the host (§8.1). One JSON object per line, sorted keys, money as strings,
times naive UTC `YYYY-MM-DDTHH:MM:SS.ffffff`:

| `t` | Fields |
| --- | --- |
| `meta` (line 1) | `version` 1, `company`, `abbr`, `cutover`, `load_id`, `sample_sha256`, `counts` |
| `user` | `key` (emp), `email` (`<user_code>@bpi.example`, lower, `[^a-z0-9._-]` → `-`), `full_name` |
| `supplier` | `key`, `code` (vendor code; becomes the ERPNext name), `name` (ont name → `supplier_details`) |
| `item` | `key` (mat, or `mat.none`), `code` (`MAT-<16 hex>` / `MAT-UNSPECIFIED`), `name` (≤ 140 chars) |
| `po` | `key`, `ts`, `date`, `supplier`, `owner`, `grand_total`, `items: [{key, item, qty, rate, amount, schedule_date}]` |
| `gr` | `key`, `ts`, `po`, `poi`, `qty`, `rate`, `owner` |
| `inv` | `key`, `ts`, `po` (null = R4, no PO link), `poi`, `supplier`, `bill_no`, `qty`, `rate`, `amount`, `due_date`, `on_hold`, `hold_comment`, `owner` |
| `pay` | `key`, `ts`, `inv`, `amount`, `owner` |

Order: `meta`, all `user`, `supplier`, `item` (each by key), then documents by `(ts, RANK, key)` with
`RANK = {"po": 0, "gr": 1, "inv": 2, "pay": 3}`. `read(path) -> Iterator[Record]` (frozen dataclasses,
Decimal money) raises `InputError(line_no, reason)` on an unknown field, a bad type or a broken order.

### 7.4 `masters.py` — `run(input_path)`

Users (only owners in the input): `email`, `first_name = full_name`, `user_type "System User"`,
`enabled 0`, `send_welcome_email 0`, no roles (they exist to own documents). Suppliers: `supplier_name
= code`, group `BPI Vendors`, `supplier_type "Company"`, `supplier_details = name`, `ct_source_key`.
Items: `item_code = code`, `item_name`, group `BPI Material Groups`, `stock_uom "Nos"`, `is_stock_item 1`,
`is_purchase_item 1`, `include_item_in_manufacturing 0`, `ct_source_key`. Existing (by email /
`ct_source_key`) → unchanged; a different `item_name` / `supplier_details` → updated.

### 7.5 Tests (3.18)

- `erpnext/ct_hooks/tests/test_input.py` (host pytest, path `erpnext/ct_hooks` on `sys.path`): a valid
  file parses; unknown field, out-of-order line, float money → `InputError` with the line number;
  fixture `erpnext/ct_hooks/tests/fixtures/input_min.jsonl` (2 POs, 3 items, 2 GR, 3 invoices incl.
  one R4, 1 payment) is the shared contract file that D3's test also checks.
- `infra/scripts/test_env_set.py`: keeps other lines; mode 0600; replaces a value; bad name refused;
  stdout holds no value.
- `tests/smoke/test_erp_bootstrap_live.py` (marker `erp`, skipped unless the erp profile is up; creates
  `ct-scratch-<pid>.localhost`, drops it in teardown): `test_bootstrap_twice_no_changes` (second run
  created = updated = 0); `test_fixtures_present` (Transit, All Supplier Groups, Nos);
  `test_fiscal_years_2017_2019`; `test_settings_values` (every value of §7.2 step 5);
  `test_ct_source_key_unique` (second PO with the same key → `frappe.UniqueValidationError`, via a
  `ct_hooks.projection.bootstrap.selftest` bench call); `test_masters_twice_no_changes`.

## 8. Task 3.19 — Projection (D10, D11)

### 8.1 Host side `ct_loader/project.py` (D3)

```python
def build_input(conn, *, sample: Path, settings: RuleSettings, load_id: str, out: Path) -> dict[str, int]
def bench(site: str, method: str, kwargs: Mapping[str, object], *, compose: Sequence[str] = COMPOSE) -> dict[str, object]
def ingest_mapping(conn, *, mapping: Path, load_id: str, loaded_at: datetime) -> dict[str, TableCounts]
def main(argv) -> int   # --site golden.localhost --stage input|masters|transactions|backfill|ingest|all
```

- `build_input`: for the POs of `sample.jsonl` (sha checked), set-based SQL per kind over `ont`, then
  `window.decide_*` per document (§5.1) with `RuleSettings.cutover`; ts and ts_quality of a GR,
  invoice or payment are those of its own event (`evt.bpi.<natural part of its key>`); owner = that
  event's `performed_by_id` (PO: `created_by_id`); PO `ts` = earliest `Create Purchase Order Item` of
  its items; `schedule_date = max(promised_date, date)`; invoice `qty, rate` from
  `invoice_qty_rate`. Masters are exactly those referenced. Writes the file, its `.sha256`, and returns
  counts per kind and per skip reason; these must equal the manifest's `expected` / `skipped` (assert;
  mismatch → exit 4).
- `bench`: `docker compose exec -T backend bench --site S execute M --kwargs <json>`; the last stdout
  line is parsed as the returned dict; non-zero exit → `ProjectError` with the exit code (stderr is
  not echoed, it may hold values).
- `ingest_mapping`: reads `data/work/erp-out/<load_id>/mapping.jsonl` (`{key, doctype, name}`);
  upserts `ont.external_id(object_key, object_type = table of the key prefix, system 'erpnext',
  external_type = doctype, external_name = name)` (`ON CONFLICT DO NOTHING`; a key mapped to another
  name → exit 4); sets `erp_name` on `purchase_order`, `goods_receipt`, `invoice` with
  `synth.common.apply_updates` (hash recomputed). `ops.load_run` step `project`.

### 8.2 ERPNext side `plan.py` (pure), `run.py`, `backfill.py` (D4)

`plan.py`: `scenario_ts(ts) -> str` (`YYYY-MM-DD HH:MM:SS.ffffff`); `posting(ts) -> tuple[str, str]`;
`po_doc(rec, ctx) -> dict`; `pr_overrides(rec) -> dict`; `pi_overrides(rec) -> dict`;
`pi_standalone_doc(rec, ctx) -> dict`; `pe_overrides(rec, ctx) -> dict`. `ctx` = company, abbr,
warehouse `Stores - C0`, cash account, supplier/item name maps.

`run.py` — `run(input_path, out_dir, commit_every=500, keep_going=False, limit=None) -> dict`:

1. `frappe.set_user("Administrator")`; `frappe.flags.mute_emails = True`. Pre-load existing
   `(doctype, ct_source_key) → name` for the four doctypes and `poi key → (PO name, row name)`.
2. For each document record in file order (skip if its key exists; count `existing`):
   - **po:** `frappe.get_doc(po_doc(...))` with `transaction_date`, `schedule_date`, items (`qty`,
     `rate`, `uom Nos`, `warehouse`, `ct_source_key`), `currency EUR`, `conversion_rate 1`,
     `ct_scenario_ts`, `ct_source_key`; insert, submit; then `doc.grand_total` must equal the
     record's `grand_total` (else `ProjectionError`, the G3.10 sum guard).
   - **gr:** `erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt(po_name)`;
     keep only the row whose `purchase_order_item` is the `poi` row; `qty = received_qty = rec.qty`,
     `rate`; `set_posting_time = 1`, `posting_date/posting_time`; ct fields; insert, submit.
   - **inv** with `po`: `make_purchase_invoice(po_name)` (same module); keep the `poi` row; `qty`,
     `rate`; `bill_no`, `bill_date`, `due_date`, `set_posting_time 1`, posting, `update_stock 0`; ct
     fields; insert, submit. **inv** without `po` (R4): `pi_standalone_doc` (supplier, items with
     `item_code`, `qty`, `rate`, no `purchase_order`); same fields. Historical hold (`on_hold`):
     `frappe.db.set_value("Purchase Invoice", name, {"on_hold": 1, "hold_comment": ...})` plus a
     Comment (skill: `db_set` leaves no Version); no `release_date`.
   - **pay:** `erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry("Purchase
     Invoice", pi_name)`; `posting_date`, `reference_no` = the payment's event id, `reference_date`,
     `paid_amount = received_amount = rec.amount`, the one reference's `allocated_amount = rec.amount`;
     ct fields; insert, submit.
   - Append `{key, doctype, name}` to `out_dir/<load_id>/mapping.jsonl`; every `commit_every`
     documents `frappe.db.commit()`, flush the mapping, write a progress line (counts, docs/s) to
     `report.json`.
   - On an exception: `frappe.db.rollback()`, record `{key, doctype, error[:500]}` in
     `errors.jsonl`, stop (default) or continue (`keep_going`). Documents rolled back with the batch
     are recreated by the next run (skip-if-exists), so a resumed run is safe.
3. Return `{created: {doctype: n}, existing: {...}, errors: n, seconds, docs_per_second}`.

`run.summary(input_path) -> dict`: the G3.10 numbers read in ERPNext (per-PO counts by type, sum of
PO `grand_total`, R4 invoices without PO link, GL and Stock Ledger postings outside 2017–2019, docs
without `ct_scenario_ts`, open POs (`To Receive and Bill`/`To Receive`), unpaid invoices
(`outstanding_amount > 0`)). Tests call it through `bench`.

`backfill.py` — `run(input_path, out_dir) -> dict`: one audited pass. A temporary table
`ct_backfill(doctype, name, owner, creation)` filled from the mapping (creation = `ct_scenario_ts`,
owner = the mapped user's email); per doctype one `UPDATE `tab<Doctype>` t JOIN ct_backfill b ...
SET t.creation = b.creation, t.owner = b.owner WHERE (t.creation, t.owner) <> (b.creation, b.owner)`,
and the same for the child tables (`Purchase Order Item`, `Purchase Receipt Item`, `Purchase Invoice
Item`, `Payment Entry Reference`) joined on `parent`; `modified` is not touched (sync reads it). One
Comment on Company `companyID_0000`: `CT projection back-fill <load_id>: <counts>`. Second run → 0 rows.

### 8.3 Order of creation (the whole `make project`, task 3.21 wires it)

`new_site.sh golden.localhost` → `bootstrap.run` → `project --stage input` → `masters.run` → **snapshot
clean-base** (§9) → `run.run` (transactions, chronological) → `backfill.run` → `project --stage ingest`
→ `rotate.run` on golden (its service key goes to `.env` as `ERPNEXT_GOLDEN_*`) → `drain.run` →
**snapshot golden**. Foundry is down during the projection (D2).

### 8.4 Tests (3.19)

- `test_plan.py` (host): `scenario_ts` and `posting` of a microsecond UTC value; `po_doc` totals =
  Σ amount; R4 standalone doc has no `purchase_order` anywhere; overrides set `set_posting_time 1`.
- `test_project.py`: `build_input` on a fake row set orders documents by `(ts, RANK, key)`; an
  after-cutover GR is skipped with its reason; an invoice before the PO date gets `po: null`; the
  written file parses with `ct_hooks.projection.input.read`; counts equal the manifest or exit 4;
  `ingest_mapping` refuses a key mapped to two names.
- `tests/smoke/test_projection_live.py` (marker `erp`; scratch site, input from
  `input_min.jsonl`): created counts 2/2/3/1; second run creates 0 (G3.11); backfill second run 0
  rows; PO `creation` equals `ct_scenario_ts`; the R4 invoice has no PO link; a duplicate `bill_no`
  posts.
- **3.22 (G3.10, G3.11)** through `run.summary`: submitted POs = 1,500 (or the D13 size); per PO
  receipts, invoices (with and without PO link) and payments equal `expected` in `sample.jsonl`;
  Σ PO `grand_total` = Σ `ont.purchase_order.grand_total_eur` of the sample within €0.01; Buying
  Settings `po_required = No`; 0 GL / Stock Ledger postings outside 2017-01-01..2019-12-31; 0
  documents without `ct_scenario_ts`; open POs > 0 and unpaid invoices > 0 (recorded);
  `ont.external_id` rows with system `erpnext` = mapping lines; a second `make project` creates 0.

## 9. Task 3.20 — Snapshots and `make reset-learner`

### 9.1 `drain.py` — `run(timeout_s=1800) -> dict`

Loop: `pending` = submitted Repost Item Valuation docs with status Queued or In Progress; 0 → return
`{pending: 0, rounds}`; else call `erpnext.stock.doctype.repost_item_valuation.repost_item_valuation.repost_entries()`
(verify the name in v16), commit, repeat; past `timeout_s` → `DrainError` with the pending count.

### 9.2 `infra/scripts/snapshot.sh KIND SITE` (KIND = clean-base | golden)

1. `df` guard (O5). 2. `drain.run` must return `pending 0` (G3.13). 3. `bench --site SITE backup
--with-files --backup-path /ct/backups/KIND/<UTC ts>`. 4. **Delete `*-site_config_backup.json`**
(it holds the site's `encryption_key`; DESIGN §5: never shared). 5. `sha256sum` → `SHA256SUMS` in that
directory; append one line to `data/work/backups/manifest.jsonl`: `{kind, site, ts, files: {name:
sha256}, erpnext: "v16.61.0", repost_pending: 0, input_sha256}`. Prints the directory and sizes only.

### 9.3 `infra/scripts/reset_learner.sh SITE [FROM=golden]` (target < 10 min, G3.14)

1. SITE matches `^learner[0-9]+\.localhost$`; `df` guard. 2. Latest `FROM` entry of `manifest.jsonl`;
`sha256sum -c` (mismatch → exit 1, nothing restored). 3. `new_site.sh SITE` if missing. 4. `bench
--site SITE restore <db.sql.gz> --with-public-files ... --with-private-files ... --db-root-username root
--db-root-password "$MARIADB_ROOT_PASSWORD" --force` inside the container (env passing, §0 rule 5).
5. `bench --site SITE execute ct_hooks.projection.rotate.run --kwargs "{'out_path':
'/ct/out/.rotate-SITE.json'}"`. 6. `python infra/scripts/env_set.py --prefix ERPNEXT_<SLUG>_ <
data/work/erp-out/.rotate-SITE.json`, then `shred -u` the file (`rm -f` if `shred` is missing).
7. `bench --site SITE clear-cache`. Prints elapsed seconds only.

`rotate.py` — `run(out_path) -> dict`:
- new `encryption_key = Fernet.generate_key().decode()` written with
  `frappe.installer.update_site_config` and set on `frappe.local.conf`;
- delete every `__Auth` row with `encrypted = 1` (unreadable under the new key), counted per
  `(doctype, fieldname)`;
- new Administrator password (32 random alphanumerics; `frappe.utils.password.update_password`);
- for the service user and every User that had an `api_key`: new `api_key` and `api_secret`
  (`frappe.generate_hash(length=15)` each; secret stored with `set_encrypted_password`);
- commit; `frappe.clear_cache()`; write `out_path` with `os.open(..., 0o600)`: `{"ADMIN_PASSWORD": ...,
  "API_KEY": <service key>, "API_SECRET": <service secret>}`; return `{rotated_users,
  deleted_encrypted, key_fingerprint: sha256(new key)[:12]}`. No secret in the return value, a log or
  an exception message.

### 9.4 Tests (3.20)

- `test_rotate.py` (host, frappe stubbed): the return dict holds no value that is in the out file;
  the out file is created with mode 0600; `deleted_encrypted` counted per field.
- `tests/smoke/test_reset_learner_live.py` (marker `erp`, needs the golden snapshot): reset
  `learner1.localhost` → elapsed < 600 s; `key_fingerprint` of learner1 ≠ golden's
  (`ct_hooks.projection.rotate.fingerprint` bench call); the golden service key (from `.env`, passed
  to the container with `-e`) gets 401 on learner1 (request to `http://127.0.0.1:8000` with `Host:
  learner1.localhost` from inside the backend container) and the new key gets 200; login with the old
  Administrator password fails; captured stdout/stderr contain none of the `.env` values involved.
- **3.22 (G3.13):** `manifest.jsonl` has a `clean-base` and a `golden` entry, every file's sha256
  verifies, `repost_pending = 0`, no `*site_config_backup*` file under `data/work/backups/`.

## 10. Speed expectations and stop rules (record measured values in RUNBOOK, task 3.24)

| Step | Volume | Expected | Stop rule |
| --- | --- | --- | --- |
| `synth` | 251,734 items; all BPI invoices; 628 employees; 76,349 POs; Change Price events; one pass over ~3.5M L1 rows + RR + repex | ≤ 8 min total (L1 pass 2–4 min); RSS < 500 MiB; core profile only (D2) | RSS > 1 GiB is a defect |
| `plant` (select + apply + check) | 100 cases | < 1 min | — |
| `sample` | ~76k POs | < 1 min | — |
| first `bridge` after fixture removal | ~35k objects, ~45k links, ~10k deletes (estimate) | ≤ 5 min | mass-delete guard (§6.2) |
| re-run `bridge` | 0 changes | ≤ 60 s (ADR-6 budget) | over 60 s: record and report |
| `project` masters | ≤ 628 users, ≤ 1,975 suppliers, materials of the sample | ≤ 10 min | — |
| `project` transactions | ~14k documents (1,500 PO, ~4k GR, ~4.5k invoices, ~4k payments; exact numbers in `sample_summary.json`) | 0.2–0.4 s per document → 50–95 min; core + erp, foundry down (D2) | after the first 500 documents, a rate below 1 document/s stops the run: report to the owner, D13 fallback `--size 500` |
| `backfill`, `drain` | 14k documents | < 1 min; < 5 min | drain timeout 30 min |
| `snapshot` (each) | DB < 1 GB | < 3 min | D: below 15 GB |
| `reset-learner` | new site + restore + rotate | < 10 min (G3.14) | — |

Disk: ERPNext golden DB about 0.3–0.6 GB, each backup about 50–150 MB compressed; a reset learner
site adds one more DB. All well inside the 53 GB; the 15 GB guard still runs first.

## 11. Decisions for ADR-17, change requests, wiring

### 11.1 Decisions made in this spec (record in ADR-17, task 3.24)

1. **Tolerance** T = €1.00 absolute (O1) in `packs/p2p/settings.json`, env override for experiments;
   strict `>`; used by R1, the R6 value impact and the simulated-log HOLD answer.
2. **Reference semantics §4.1 bind Phase 4** (R2 ties do not fire; R3 thresholds 0.5% / 30 d / 0.8;
   R5 total equal to the limit does not fire; R6 increases only, by value impact; R7 for BPI =
   requisition exists, not rejected, created before the PO item; R8 compares UTC dates).
3. **Catalog classes** (0010): `purchase_order.approved_by_id` → assigned_for_teaching;
   `supplier.payment_terms` → synthetic; `legal_entity.*` and `email.*` → synthetic, source system
   `synthetic`; `invoice.due_date` stays derived (the one G3.6 exemption). Class follows the source
   that fills most rows.
4. **R6 prices** in two new `process_event` columns, outside `_ont_hash` and the bridge (ProcessEvent is
   not bridged); pack decision in 3.13 (§11.2).
5. **Authority matrix** is role → limit for every document type (the per-type dimension of DESIGN §2
   is dropped in v1). Natural R5 fires only for POs above €10M (approvers are assigned within limit).
6. **GR quantities** split the item quantity over its GRs; BPI GR values are cumulative and are not
   used to derive quantities.
7. **Synthetic LEIs** `CTSY00…` with ISO 7064 check digits, checked absent from L1 in one streamed
   pass; GLEIF records give only jurisdiction, status and exception category (templates); no real LEI
   or name enters `ont`. Keys `le.syn.<lei>` (D12).
8. **Email** threads are synthetic; Enron does not go into `ont.email`.
9. **Seeds:** `CT_SYNTH_SEED` per installation in `.env`; plant seeds only in `trainer/.env`; only
   fingerprints stored. The golden build's synth seed never leaves the trainer machine, so learners
   cannot regenerate synthetic values and diff them against planted ones.
10. **Planting is invisible by metadata** (no change to `_src_system`, `_load_id`, `_loaded_at`,
    catalog); upstream re-runs revert it, so the pipeline order is fixed and **G3.8 is amended** to
    "the chain's end state has equal per-table content hashes".
11. **Residual leak accepted:** a planted change to an observed value differs from the raw BPI file,
    which learners have. Mitigations: the hidden set never enters learner data; forced sample POs
    carry 3 decoys each and no marker.
12. **Hidden set** is selected in the learner database (schema `trainer`, never in a learner dump) and
    applied only to a marking copy built at packaging time (Phase 6).
13. G3.12 "both repos" = this repo and the open-foundry fork; the private trainer repo holds the answer
    key. The trainer repo has no remote until the owner says (O4).
14. **Window rules** (§5.1): only documents dated before the cutover and inside FY 2017–2019 are
    projected; invoices dated before their PO go without PO link (R4); GRs and payments before their
    parent, cancelled invoices and `ts_quality ≠ OK` documents stay in `ont` only; the simulated log
    (2024) is never projected [M].
15. **One ERPNext document per `ont` GR, invoice and payment** (the `external_id` key is 1:1); payments
    are projected so paid history is paid in ERPNext.
16. **ERPNext settings:** over-billing and over-receipt allowed only for System Manager (the projection
    runs as Administrator; learners never get the role); duplicate supplier invoice numbers allowed;
    time zone UTC; rounded totals off.
17. **Custom field `ct_source_key`** (unique) on PO, PR, PI, PE, Supplier, Item (not unique on PO Item)
    is the skip-if-exists key, beside `ct_scenario_ts` and `ct_action_id`.
18. **Service user** `ct-service@ct.localhost`; API keys only from `rotate.py`; secrets only in `.env`.
19. **Sites** `golden.localhost`, `learner<N>.localhost`; `*-site_config_backup.json` deleted at backup;
    `reset-learner` restores from golden by default (G3.14), `FROM=clean-base` optional.
20. **Slice:** `_src_system = 'fixture'` excluded by predicate and deleted from `ont` after a backup
    (O2); RUNBOOK order `gate2 → remove-fixture → bridge → gate3`; every many-to-one link upsert sends
    `replaceExisting: true`; mass-delete guard needs `--allow-mass-delete` once.
21. P-DQ-3 is a tie trap, not a true order reversal: XES event ids are positional, so a reversed tie
    cannot be planted without changing ids.
22. `ops.load_run` steps gain `sample`, `snapshot`, `remove_fixture`; planting is never logged there.
23. Sample population excludes cancelled POs and POs with an item value ≤ 0 or without quantity.

### 11.2 Change requests to tasks outside this spec

- **3.13 (pack):** decide on ProcessEvent `priceBeforeEur` / `priceAfterEur` (Float, optional;
  recommended yes). If added: `ont_hash.OBJECT_PROPERTIES["ProcessEvent"]`, `build_ont` `COLUMNS` and
  `CARRY_COLUMNS["process_event"]` gain both (until then `merge` leaves them untouched, because it
  sets only listed columns). The provenance export must read 0010's rows (same INSERT format as 0006,
  later file wins) and `ALTER TABLE ... ADD COLUMN`, so `provenance.yaml` shows the class changes.
- **3.8 (0008):** restate `supplier.name` (class `observed`) in the INSERT … ON CONFLICT form so the
  export sees it, or 3.13 parses the UPDATE form.
- **3.21 (Sonnet):** targets `synth`, `plant` (`uv run --project trainer python -m ct_trainer.run
  select|apply|check|key --set public`), `sample`, `remove-fixture`, `bridge` (slice by default),
  `project` (the §8.3 chain), `snapshot KIND=`, `reset-learner SITE= FROM=`; compose mounts on
  backend, queue-short, queue-long, scheduler: `../data/work:/ct/work:ro`, `../data/work/erp-out:/ct/out`,
  `../data/work/backups:/ct/backups` (directories created by the Makefile, owner uid 1000);
  `.env.example` adds an empty `CT_SYNTH_SEED` entry (no value), `CT_SAMPLE_SEED=20261213`, `CT_MATCH_TOLERANCE_EUR=`;
  `local_env.sh` fills `CT_SYNTH_SEED`; gitleaks with `.gitleaks.toml` in CI. `data/work/` and
  `trainer/` are already git-ignored.
- **3.22:** the assertions at the end of §2, §3, §4.8, §5, §6, §8, §9.
- **3.24:** ADR-17 items of §11.1; RUNBOOK sections "Synthetic layer", "Planting (trainer)", "ERPNext
  projection" with the §10 measurements.

### 11.3 Open points

None block the work. Two depend on measurements: the projection rate (D13 fallback, §10) and the
first-run bridge time. ERPNext names marked "verify" are checked in the v16.61.0 source before coding.
