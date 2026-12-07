"""De-duplication (Phase 1, task 1.6; DESIGN section 11, EXECUTION_PLAN Phase 1).

Exact: identical content (the same SHA-256) is one content object with many locations. Each
location keeps its own ACL, and nothing is deleted.

Near-duplicate: a MinHash estimate of the Jaccard similarity of word 3-grams. A pair at or above
THRESHOLD is linked, never merged. The link is only made when the pair also has the same numbers
and dates (the hard-negative guard): "net 30 days" and "net 60 days" are different facts however
similar the rest of the text is, and so are two different dates. The embedding threshold (0.97)
is not implemented here. It needs an embedding model: BAAI/bge-small-en-v1.5 is approved
(ADR-13, item 8) but not wired, and its threshold is set by calibration (D3).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass

THRESHOLD = 0.85
PERMUTATIONS = 128
SHINGLE = 3

_WORD = re.compile(r"[a-z0-9]+")
_FACT = re.compile(r"\d+(?:[.:/\-,]\d+)*")


@dataclass(frozen=True)
class Location:
    """One place a content object was seen, with the ACL that place carries."""

    source_system: str
    source_uri: str
    source_version: str | None
    acl_principals: tuple[str, ...]


class ExactIndex:
    """Content hash to every location that carries it. The first location is not special."""

    def __init__(self) -> None:
        self._locations: dict[str, list[Location]] = {}

    def add(self, content_hash: str, location: Location) -> bool:
        """Record the location. True when this content was new, False when it was a duplicate."""
        known = content_hash in self._locations
        bucket = self._locations.setdefault(content_hash, [])
        if location not in bucket:
            bucket.append(location)
        return not known

    def locations(self, content_hash: str) -> tuple[Location, ...]:
        return tuple(self._locations.get(content_hash, ()))

    def duplicate_groups(self) -> dict[str, tuple[Location, ...]]:
        """Only the content seen at more than one location."""
        return {
            content_hash: tuple(locations)
            for content_hash, locations in self._locations.items()
            if len(locations) > 1
        }


def _shingles(text: str) -> set[str]:
    words = _WORD.findall(text.lower())
    if len(words) <= SHINGLE:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def minhash(text: str) -> tuple[int, ...]:
    """A signature of PERMUTATIONS minimum hashes. Identical text always gives the same one."""
    shingles = _shingles(text)
    if not shingles:
        return tuple(0 for _ in range(PERMUTATIONS))
    signature: list[int] = []
    for seed in range(PERMUTATIONS):
        prefix = f"{seed}:".encode()
        signature.append(
            min(
                int.from_bytes(
                    hashlib.blake2b(prefix + shingle.encode("utf-8"), digest_size=8).digest(),
                    "big",
                )
                for shingle in shingles
            )
        )
    return tuple(signature)


def estimated_jaccard(left: tuple[int, ...], right: tuple[int, ...]) -> float:
    """The share of signature slots that agree: an unbiased estimate of Jaccard similarity."""
    if len(left) != len(right) or not left:
        raise ValueError("signatures must be non-empty and the same length")
    return sum(a == b for a, b in zip(left, right, strict=True)) / len(left)


def facts(text: str) -> frozenset[str]:
    """The numbers and dates in a text: the part that must match for two texts to be linked."""
    return frozenset(_FACT.findall(text))


def is_near_duplicate(left: str, right: str, threshold: float = THRESHOLD) -> bool:
    """Similar enough to link, and the same numbers and dates (the hard-negative guard)."""
    if facts(left) != facts(right):
        return False
    return estimated_jaccard(minhash(left), minhash(right)) >= threshold


def near_duplicate_links(texts: Mapping[str, str]) -> list[tuple[str, str]]:
    """Linked pairs of keys whose texts are near-duplicates, as sorted (key, key) pairs.

    Pairwise comparison, which is fine at demo size. Larger sets need a banded index first.
    """
    ordered = sorted(texts)
    links: list[tuple[str, str]] = []
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if is_near_duplicate(texts[left], texts[right]):
                links.append((left, right))
    return links
