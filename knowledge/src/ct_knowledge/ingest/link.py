"""Entity linking (PHASE_8_PLAN D1 and section 2 step 2, task 8.3).

A document links to ontology keys written in its text: sup.* (supplier), po.* (purchase order) and
inv.* (invoice). A key is validated when it exists in the ontology. Validation reads only the id
columns, because the ingest role (ct_kl_ingest) is granted SELECT on id and nothing else in ont.
Vendor codes and PO numbers in plain text are not linked here; the router resolves those at query
time through the reader views.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

ID_PATTERN: Final = re.compile(r"\b(sup|po|inv)\.[a-z0-9]+\.[A-Za-z0-9._@-]+")
OBJECT_TYPE: Final[dict[str, str]] = {"sup": "supplier", "po": "purchase_order", "inv": "invoice"}
ID_QUERIES: Final[tuple[str, ...]] = (
    "SELECT id FROM ont.supplier",
    "SELECT id FROM ont.purchase_order",
    "SELECT id FROM ont.invoice",
)


@dataclass(frozen=True)
class Link:
    """A document-to-key link. validated is True when the key exists in the ontology."""

    object_type: str
    object_key: str
    validated: bool


@dataclass(frozen=True)
class KeyIndex:
    """Every ontology id a link may point at."""

    keys: frozenset[str]


def candidates(text: str) -> list[tuple[str, str]]:
    """(object_type, key) for every id in the text, in order of appearance, each key once."""
    seen: set[str] = set()
    found: list[tuple[str, str]] = []
    for match in ID_PATTERN.finditer(text):
        key = match.group(0).rstrip(".")
        if key in seen:
            continue
        seen.add(key)
        found.append((OBJECT_TYPE[match.group(1)], key))
    return found


def link(text: str, index: KeyIndex) -> list[Link]:
    """Links for the candidates in the text. Unknown keys are kept, marked not validated."""
    return [
        Link(object_type=object_type, object_key=key, validated=key in index.keys)
        for object_type, key in candidates(text)
    ]


def load_index(conn: Any) -> KeyIndex:
    """All supplier, purchase order and invoice ids. Read-only: only SELECT on the id column."""
    keys: set[str] = set()
    for statement in ID_QUERIES:
        with conn.cursor() as cur:
            cur.execute(statement)
            keys.update(row[0] for row in cur.fetchall())
    return KeyIndex(keys=frozenset(keys))


def links_for(texts: Iterable[str], index: KeyIndex) -> list[list[Link]]:
    """Links for each text, in the same order."""
    return [link(text, index) for text in texts]
