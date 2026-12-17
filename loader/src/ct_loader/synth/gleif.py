"""Reading the landed GLEIF golden copies for the synthetic LEIs (Phase 3, task 3.9, B7; spec §2.5).

The three zips are streamed: `zipfile` opens the one CSV member and `csv` reads it row by row, so
nothing is extracted to disk and memory stays bounded. Only the columns the synthetic layer needs
are kept. The real LEIs and legal names never leave this module: they are used to pick templates and
to mark LEIs taken, and the synthetic entities copy only jurisdiction, status and reporting
exceptions from a template.

Three passes over the inputs (the scan): the lei2 pass marks candidate LEIs taken and keeps the
20,000 smallest-draw templates; the rr pass marks templates that are the start of an ACTIVE
IS_DIRECTLY_CONSOLIDATED_BY relation; the repex pass attaches reporting exceptions to templates.
"""

from __future__ import annotations

import csv
import heapq
import io
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from ct_loader.synth.common import SynthError, draw

GENERATOR: Final[str] = "lei"
VERSION: Final[str] = "1"
FILES: Final[Mapping[str, str]] = {
    "lei2": "20261202-0000-gleif-goldencopy-lei2-golden-copy.csv.zip",
    "rr": "20261202-0000-gleif-goldencopy-rr-golden-copy.csv.zip",
    "repex": "20261202-0000-gleif-goldencopy-repex-golden-copy.csv.zip",
}
REQUIRED: Final[Mapping[str, tuple[str, ...]]] = {
    "lei2": (
        "LEI",
        "Entity.LegalName",
        "Entity.LegalJurisdiction",
        "Entity.EntityStatus",
        "Registration.RegistrationStatus",
    ),
    "rr": (
        "Relationship.StartNode.NodeID",
        "Relationship.EndNode.NodeID",
        "Relationship.RelationshipType",
        "Relationship.RelationshipStatus",
    ),
    "repex": ("LEI", "Exception.Category", "Exception.Reason.1"),
}
TEMPLATE_K: Final[int] = 20_000
TEMPLATE_STATUSES: Final[frozenset[str]] = frozenset({"ISSUED", "LAPSED", "RETIRED"})
CLASSES: Final[tuple[str, ...]] = ("plain", "child", "repex", "lapsed", "retired")


@dataclass
class Template:
    """A real registration whose shape (status, parent, exceptions) a synthetic entity copies."""

    lei: str
    jurisdiction: str | None
    status: str
    has_parent: bool
    reporting_exceptions: str | None


@dataclass(frozen=True)
class TemplateScan:
    """LEIs of the candidate set that exist in the golden copy, and the templates by class."""

    taken: frozenset[str]
    pools: Mapping[str, tuple[Template, ...]] = field(default_factory=dict)


def template_key(seed: str, lei: str) -> float:
    """The draw that orders templates (spec §2.5: sorted by (draw, LEI))."""
    return draw(seed, GENERATOR, VERSION, lei, 0)


def template_class(template: Template) -> str:
    """The stratum a template serves: status first, then exceptions, then a parent."""
    if template.status == "LAPSED":
        return "lapsed"
    if template.status == "RETIRED":
        return "retired"
    if template.reporting_exceptions:
        return "repex"
    if template.has_parent:
        return "child"
    return "plain"


def iter_records(path: Path, kind: str, columns: Sequence[str]) -> Iterator[tuple[str, ...]]:
    """Rows of one golden-copy zip as tuples of the named columns, streamed.

    Refuses a file whose header lacks a required column (the error names the column). Opens the one
    CSV member in place; nothing is written to disk.
    """
    required = REQUIRED[kind]
    with zipfile.ZipFile(path) as archive:
        members = archive.namelist()
        if len(members) != 1:
            raise SynthError(f"{kind}: expected one CSV member in the zip")
        with archive.open(members[0]) as raw:
            reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))
            header = next(reader, [])
            missing = [name for name in required if name not in header]
            if missing:
                raise SynthError(f"{kind}: header lacks {', '.join(missing)}")
            index = [header.index(name) for name in columns]
            for row in reader:
                yield tuple(row[i] for i in index)


def scan_templates(
    seed: str,
    candidates: frozenset[str],
    paths: Mapping[str, Path],
    *,
    k: int = TEMPLATE_K,
) -> TemplateScan:
    """The taken candidate LEIs and the template pools, from the three golden copies.

    Keeps at most k templates: the k smallest (draw, LEI) among ISSUED, LAPSED and RETIRED rows,
    using a bounded heap so memory does not grow with the file.
    """
    taken: set[str] = set()
    heap: list[tuple[float, str]] = []
    info: dict[str, Template] = {}
    for lei_value, jurisdiction, status in iter_records(
        paths["lei2"],
        "lei2",
        ("LEI", "Entity.LegalJurisdiction", "Registration.RegistrationStatus"),
    ):
        if lei_value in candidates:
            taken.add(lei_value)
        if status not in TEMPLATE_STATUSES or lei_value in info:
            continue
        heapq.heappush(heap, (-template_key(seed, lei_value), lei_value))
        info[lei_value] = Template(lei_value, jurisdiction or None, status, False, None)
        if len(heap) > k:
            _, dropped = heapq.heappop(heap)
            del info[dropped]

    for start, rel_type, rel_status in iter_records(
        paths["rr"],
        "rr",
        (
            "Relationship.StartNode.NodeID",
            "Relationship.RelationshipType",
            "Relationship.RelationshipStatus",
        ),
    ):
        if rel_type == "IS_DIRECTLY_CONSOLIDATED_BY" and rel_status == "ACTIVE" and start in info:
            info[start].has_parent = True

    exceptions: dict[str, set[str]] = {}
    for lei_value, category, reason in iter_records(
        paths["repex"],
        "repex",
        ("LEI", "Exception.Category", "Exception.Reason.1"),
    ):
        if lei_value in info:
            exceptions.setdefault(lei_value, set()).add(f"{category}:{reason}")
    for lei_value, values in exceptions.items():
        info[lei_value].reporting_exceptions = ";".join(sorted(values))

    by_class: dict[str, list[Template]] = {name: [] for name in CLASSES}
    for template in info.values():
        by_class[template_class(template)].append(template)
    pools = {
        name: tuple(sorted(pool, key=lambda t: (template_key(seed, t.lei), t.lei)))
        for name, pool in by_class.items()
    }
    return TemplateScan(taken=frozenset(taken), pools=pools)
