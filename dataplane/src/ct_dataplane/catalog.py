"""Provenance catalog rules (docs/DESIGN.md section 4).

Every property of every ontology object has exactly one provenance class, and every ontology
column needs one row in `ont.property`. The functions here are pure so they run without a
database; the live check against `ont` lives in the integration smoke test.
"""

from __future__ import annotations

from collections.abc import Iterable

PROVENANCE_CLASSES: frozenset[str] = frozenset(
    {"observed", "derived", "assigned_for_teaching", "synthetic", "planted"}
)


def is_provenance_class(value: str) -> bool:
    """True when value is one of the five provenance classes, spelled exactly."""
    return value in PROVENANCE_CLASSES


def missing_catalog_rows(
    columns: Iterable[tuple[str, str]],
    catalog: Iterable[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Return the (object_type, name) pairs that have a column but no catalog row.

    Duplicates are removed and the result is sorted, so the CI failure message is stable.
    Catalog rows with no matching column are not an error: a property can be retired first.
    """
    catalogued = set(catalog)
    return sorted({pair for pair in columns if pair not in catalogued})
