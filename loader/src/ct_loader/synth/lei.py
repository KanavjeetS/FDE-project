"""Synthetic legal entities and LEIs (Phase 3, task 3.9, generator B7; spec §2.5).

Every BPI and simulated supplier gets one synthetic legal entity, and child suppliers share a
synthetic parent. A synthetic LEI is "CTSY" + "00" + 12 characters + 2 ISO 7064 check digits, so it
never equals a real LEI (the candidates are checked against the golden copy). The status,
jurisdiction and reporting exceptions are copied from a real template of the same stratum; the
legal name is generated from two word lists.

Writes: ont.legal_entity rows (parents first, FK) and ont.supplier.legal_entity_id. Real LEIs and
legal names never reach ont.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

import psycopg

from ct_dataplane.bridge.keys import make_key
from ct_dataplane.db import REPO_ROOT
from ct_loader.land import verify as verify_landed
from ct_loader.runlog import TableCounts
from ct_loader.synth import gleif
from ct_loader.synth.common import (
    GenResult,
    OutputHash,
    SynthError,
    apply_updates,
    draw,
    insert_or_update,
    pick,
    stream,
    weighted,
)
from ct_loader.upsert import ORG_ID, hash_row

NAME: Final[str] = gleif.GENERATOR
VERSION: Final[str] = gleif.VERSION
PREFIX: Final[str] = "CTSY"
ALNUM: Final[str] = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ATTEMPTS: Final[int] = 3
LEI_SHAPE: Final[re.Pattern[str]] = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")
STRATA: Final[tuple[str, ...]] = gleif.CLASSES
STRATUM_WEIGHTS: Final[tuple[tuple[str, Decimal], ...]] = (
    ("plain", Decimal("0.50")),
    ("child", Decimal("0.20")),
    ("repex", Decimal("0.15")),
    ("lapsed", Decimal("0.10")),
    ("retired", Decimal("0.05")),
)
GROUP_MIN: Final[int] = 2
GROUP_SPAN: Final[int] = 4  # group size = 2 + int(u * 4), so 2..5
FORMS: Final[Mapping[str, str]] = {
    "NL": "B.V.",
    "DE": "GmbH",
    "GB": "Ltd",
    "FR": "SAS",
    "US": "Inc.",
}
ADJECTIVES: Final[tuple[str, ...]] = (
    "Northern", "Summit", "Harbor", "Crescent", "Meridian", "Silver", "Granite", "Juniper",
    "Atlas", "Cobalt", "Ember", "Falcon", "Glacier", "Harvest", "Indigo", "Jade", "Keystone",
    "Lantern", "Maple", "Nimbus", "Onyx", "Pioneer", "Quartz", "Riverside", "Sable", "Timber",
    "Upland", "Vantage", "Willow", "Xenon", "Yarrow", "Zephyr", "Ashford", "Bridgeway", "Cedar",
    "Driftwood", "Eastgate", "Foxglove", "Greystone", "Hollow",
)  # fmt: skip
NOUNS: Final[tuple[str, ...]] = (
    "Logistics", "Components", "Systems", "Industries", "Supply", "Works", "Trading", "Partners",
    "Holdings", "Solutions", "Engineering", "Materials", "Packaging", "Distribution",
    "Electronics", "Foods", "Freight", "Instruments", "Chemicals", "Plastics", "Textiles",
    "Machinery", "Tooling", "Office", "Surfaces", "Metals", "Polymers", "Devices", "Labs",
    "Networks", "Services", "Ventures", "Resources", "Analytics", "Fabrication", "Controls",
    "Dynamics", "Imports", "Exports", "Concepts",
)  # fmt: skip
SUPPLIER_SQL: Final[str] = (
    "SELECT * FROM ont.supplier WHERE _src_system IN ('bpi', 'sim') ORDER BY id"
)
RAW_ROOT: Final[Path] = REPO_ROOT / "data" / "raw"
Conn = psycopg.Connection[tuple[object, ...]]


def _iso_number(text: str) -> int:
    """ISO 7064 digits: a digit stays one digit, a letter is its two-digit value (A=10 .. Z=35)."""
    return int("".join(str(int(ch, 36)) for ch in text))


def lei_check_digits(body: str) -> str:
    """The two check digits that make the 20-character LEI pass the mod-97 test."""
    if len(body) != 18:
        raise ValueError("the body of an LEI has 18 characters")
    return f"{98 - _iso_number(body + '00') % 97:02d}"


def lei_valid(lei: str) -> bool:
    """True for a 20-character LEI whose digits are divisible by 97 with remainder 1."""
    return bool(LEI_SHAPE.fullmatch(lei)) and _iso_number(lei) % 97 == 1


def make_lei(seed: str, entity_key: str, attempt: int) -> str:
    """The synthetic LEI of one entity for one attempt (spec §2.5)."""
    digest = hashlib.sha256(f"{seed}|{NAME}|{VERSION}|{entity_key}|{attempt}".encode()).digest()
    middle = "".join(ALNUM[byte % 36] for byte in digest[:12])
    body = f"{PREFIX}00{middle}"
    return body + lei_check_digits(body)


def attempt_leis(seed: str, entity_key: str) -> tuple[str, ...]:
    """The candidate LEIs of one entity, attempts 0 to ATTEMPTS-1."""
    return tuple(make_lei(seed, entity_key, attempt) for attempt in range(ATTEMPTS))


def legal_form(jurisdiction: str | None) -> str:
    """The legal form by the first two characters of the jurisdiction (US-DE is US)."""
    return FORMS.get((jurisdiction or "")[:2], "Ltd")


def base_name(seed: str, entity_key: str, jurisdiction: str | None) -> str:
    """ "<ADJECTIVE> <NOUN> <FORM>", both words drawn from the entity key."""
    adjective = pick(seed, NAME, VERSION, entity_key, ADJECTIVES, slot=1)
    noun = pick(seed, NAME, VERSION, entity_key, NOUNS, slot=2)
    return f"{adjective} {noun} {legal_form(jurisdiction)}"


def dedupe_names(names: Mapping[str, str]) -> dict[str, str]:
    """A repeated name gets " <n>" from its second occurrence on, in key order."""
    seen: Counter[str] = Counter()
    result: dict[str, str] = {}
    for key in sorted(names):
        base = names[key]
        seen[base] += 1
        result[key] = base if seen[base] == 1 else f"{base} {seen[base]}"
    return result


def group_children(seed: str, child_keys: Sequence[str]) -> tuple[list[list[str]], list[str]]:
    """Consecutive groups of 2..5 child suppliers, after sorting by (draw(slot=2), key).

    The group size is 2 + int(u * 4) with u = draw(slot=3) of the group's first key. A group never
    leaves a single child behind; a child that cannot form a group is returned as lonely.
    """
    ordered = sorted(set(child_keys), key=lambda k: (draw(seed, NAME, VERSION, k, 2), k))
    groups: list[list[str]] = []
    start = 0
    while len(ordered) - start >= GROUP_MIN:
        remaining = len(ordered) - start
        size = GROUP_MIN + int(draw(seed, NAME, VERSION, ordered[start], 3) * GROUP_SPAN)
        if remaining - size == 1:
            size = size - 1 if size > GROUP_MIN else size + 1
        groups.append(ordered[start : start + size])
        start += size
    return groups, ordered[start:]


@dataclass(frozen=True)
class StrataPlan:
    """The stratum of every supplier, and the parent entity key of every child supplier."""

    stratum_of: dict[str, str]
    parent_of: dict[str, str]


def plan_strata(seed: str, supplier_keys: Sequence[str]) -> StrataPlan:
    """Strata by weight; child groups get the parent key "parent|<first supplier key>"."""
    keys = sorted(set(supplier_keys))
    stratum_of = {key: weighted(seed, NAME, VERSION, key, STRATUM_WEIGHTS) for key in keys}
    children = [key for key in keys if stratum_of[key] == "child"]
    groups, lonely = group_children(seed, children)
    parent_of: dict[str, str] = {}
    for group in groups:
        parent = f"parent|{group[0]}"
        for member in group:
            parent_of[member] = parent
    for key in lonely:
        stratum_of[key] = "plain"
    return StrataPlan(stratum_of=stratum_of, parent_of=parent_of)


@dataclass(frozen=True)
class PlannedEntity:
    key: str
    lei: str
    legal_name: str
    status: str
    jurisdiction: str | None
    reporting_exceptions: str | None
    parent_key: str | None
    stratum: str


@dataclass(frozen=True)
class EntityPlan:
    """Parents first, then the supplier entities by key. Entity key = supplier id for suppliers."""

    entities: tuple[PlannedEntity, ...]
    supplier_entity: dict[str, str]


def assign_templates(
    stratum_of: Mapping[str, str],
    pools: Mapping[str, Sequence[gleif.Template]],
) -> dict[str, gleif.Template]:
    """Per stratum: entities sorted by key take the pool's templates in order, cycling."""
    chosen: dict[str, gleif.Template] = {}
    for stratum in STRATA:
        members = sorted(key for key, value in stratum_of.items() if value == stratum)
        if not members:
            continue
        pool = pools.get(stratum, ())
        if not pool:
            raise SynthError(f"no {stratum} templates in the GLEIF files")
        for index, key in enumerate(members):
            chosen[key] = pool[index % len(pool)]
    return chosen


def plan_entities(
    seed: str,
    supplier_keys: Sequence[str],
    paths: Mapping[str, Path],
    *,
    k: int = gleif.TEMPLATE_K,
) -> EntityPlan:
    """The synthetic entities of the suppliers and their parents, with no database access."""
    strata = plan_strata(seed, supplier_keys)
    stratum_of = dict(strata.stratum_of)
    parents = sorted(set(strata.parent_of.values()))
    for parent in parents:
        stratum_of[parent] = "plain"
    keys = sorted(stratum_of)
    attempts = {key: attempt_leis(seed, key) for key in keys}
    candidates = frozenset(value for triple in attempts.values() for value in triple)
    scan = gleif.scan_templates(seed, candidates, paths, k=k)
    templates = assign_templates(stratum_of, scan.pools)

    leis: dict[str, str] = {}
    for key in keys:
        free = [value for value in attempts[key] if value not in scan.taken]
        if not free:
            raise SynthError("every candidate LEI of an entity is taken in the GLEIF files")
        leis[key] = free[0]
    if len(set(leis.values())) != len(leis):
        raise SynthError("two synthetic entities drew the same LEI")

    names = dedupe_names({key: base_name(seed, key, templates[key].jurisdiction) for key in keys})
    parent_set = set(parents)
    ordered = [*parents, *(key for key in keys if key not in parent_set)]
    entities = tuple(
        PlannedEntity(
            key=key,
            lei=leis[key],
            legal_name=names[key],
            status=templates[key].status,
            jurisdiction=templates[key].jurisdiction,
            reporting_exceptions=templates[key].reporting_exceptions,
            parent_key=strata.parent_of.get(key),
            stratum=stratum_of[key],
        )
        for key in ordered
    )
    suppliers = {key: key for key in keys if key not in parent_set}
    return EntityPlan(entities=entities, supplier_entity=suppliers)


def generate(
    conn: Conn,
    *,
    seed: str,
    load_id: str,
    loaded_at: datetime,
    raw_root: Path = RAW_ROOT,
) -> GenResult:
    """Write the synthetic legal entities and the supplier links (one transaction).

    Each golden-copy file is checked against raw.manifest first (land.verify); nothing is extracted.
    """
    paths = {kind: raw_root / "gleif" / name for kind, name in gleif.FILES.items()}
    with conn.transaction(), conn.cursor() as cur:
        for name in gleif.FILES.values():
            verify_landed(conn, raw_root, f"gleif/{name}")
        suppliers = list(stream(lambda: conn.cursor(name=f"{NAME}_sup"), SUPPLIER_SQL, {}))
        plan = plan_entities(seed, [str(row["id"]) for row in suppliers], paths)
        leis = {entity.key: entity.lei for entity in plan.entities}

        rows: list[dict[str, object]] = []
        for entity in plan.entities:
            parent = None if entity.parent_key is None else leis[entity.parent_key]
            row: dict[str, object] = {
                "id": make_key("le", "syn", entity.lei),
                "_src_system": "synthetic",
                "_src_record_id": entity.lei,
                "org_id": ORG_ID,
                "lei": entity.lei,
                "legal_name": entity.legal_name,
                "status": entity.status,
                "jurisdiction": entity.jurisdiction,
                "reporting_exceptions": entity.reporting_exceptions,
                "parent_id": None if parent is None else make_key("le", "syn", parent),
            }
            row["_ont_hash"] = hash_row("LegalEntity", row)
            rows.append(row)
        entity_counts = insert_or_update(
            cur,
            table="ont.legal_entity",
            rows=rows,
            load_id=load_id,
            loaded_at=loaded_at,
            link_columns=("parent_id",),
        )

        by_id = {str(row["id"]): row for row in suppliers}
        supplier_rows: list[tuple[str, dict[str, object]]] = []
        for supplier, entity_key in plan.supplier_entity.items():
            link = make_key("le", "syn", leis[entity_key])
            base = by_id[supplier]
            values: dict[str, object] = {
                "legal_entity_id": link,
                "_ont_hash": hash_row("Supplier", {**base, "legal_entity_id": link}),
            }
            supplier_rows.append((supplier, values))
        supplier_counts = apply_updates(
            cur,
            table="ont.supplier",
            columns=("legal_entity_id",),
            rows=supplier_rows,
            load_id=load_id,
            loaded_at=loaded_at,
        )

    strata_counts = Counter(entity.stratum for entity in plan.entities)
    params: dict[str, object] = {
        "strata": {name: strata_counts.get(name, 0) for name in STRATA},
        "entities": len(plan.entities),
    }
    output = OutputHash()
    for row in rows:
        output.add(
            str(row["id"]),
            {
                key: row[key]
                for key in (
                    "lei",
                    "legal_name",
                    "status",
                    "jurisdiction",
                    "reporting_exceptions",
                    "parent_id",
                )
            },
        )
    for supplier, values in supplier_rows:
        output.add(supplier, {"legal_entity_id": values["legal_entity_id"]})
    output.add("_params", params)
    counts: dict[str, TableCounts] = {
        "ont.legal_entity": entity_counts,
        "ont.supplier": supplier_counts,
    }
    return GenResult(
        name=NAME,
        version=VERSION,
        counts=counts,
        rows_out=len(rows) + len(supplier_rows),
        output_sha256=output.hexdigest(),
        params=params,
    )
