"""De-duplication (PHASE_8_PLAN D12, task 8.3).

Exact: the sha256 of the bytes is the content hash. One content object can have many locations.
Near: MinHash of word 3-grams (ct_dataplane.dedup, the Phase 1 reference) with banded
candidate search, then the same verification as Phase 1: estimated Jaccard at least THRESHOLD AND
the same numbers and dates (the hard-negative guard). Near copies share a near group; nothing is
deleted. The group id is the smallest content key in the group.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from ct_dataplane.dedup import PERMUTATIONS, THRESHOLD, estimated_jaccard, facts, minhash

BANDS: Final = 32
ROWS: Final = PERMUTATIONS // BANDS
FINAL_STATUSES: Final = frozenset({"signed", "approved"})


@dataclass(frozen=True)
class Member:
    """A document in a near group, with what decides which copy is shown first."""

    key: str
    status: str
    day: str


def exact_hash(data: bytes) -> str:
    """The content hash: sha256 hex of the bytes."""
    return hashlib.sha256(data).hexdigest()


def _find(parent: dict[str, str], key: str) -> str:
    while parent[key] != key:
        parent[key] = parent[parent[key]]
        key = parent[key]
    return key


def near_groups(texts: Mapping[str, str], *, threshold: float = THRESHOLD) -> dict[str, str]:
    """Group id for every key. Keys in one group are near copies; singletons map to themselves."""
    signatures = {key: minhash(text) for key, text in texts.items()}
    numbers = {key: facts(text) for key, text in texts.items()}
    buckets: dict[tuple[int, tuple[int, ...]], list[str]] = {}
    for key, signature in signatures.items():
        for band in range(BANDS):
            part = signature[band * ROWS : (band + 1) * ROWS]
            buckets.setdefault((band, part), []).append(key)
    parent = {key: key for key in texts}
    for members in buckets.values():
        ordered = sorted(members)
        for index, left in enumerate(ordered):
            for right in ordered[index + 1 :]:
                if _find(parent, left) == _find(parent, right):
                    continue
                if numbers[left] != numbers[right]:
                    continue
                if estimated_jaccard(signatures[left], signatures[right]) >= threshold:
                    low, high = sorted((_find(parent, left), _find(parent, right)))
                    parent[high] = low
    return {key: _find(parent, key) for key in texts}


def canonical_key(members: Sequence[Member]) -> str:
    """The copy to show first: signed or approved, then the earliest date, then the key."""
    if not members:
        raise ValueError("a group needs at least one member")
    ranked = min(
        members,
        key=lambda m: (0 if m.status in FINAL_STATUSES else 1, m.day or "9999-12-31", m.key),
    )
    return ranked.key
