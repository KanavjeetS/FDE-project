"""Ontology keys: <prefix>.<source>.<natural> (Phase 2, task 2.11; ADR-16 input).

The separator is '.' because OpenFGA rejects ':' and '#' in object ids (probed 12 Dec 2026;
the owner approved the deviation from DESIGN.md:119). The prefix and the source contain no dot,
so a key splits on its first two dots. The natural part may contain dots, never ':', '#' or
whitespace: make_key() replaces every other character with '-', so the colon form cannot be
produced.
"""

from __future__ import annotations

import re
from typing import Final

PREFIXES: Final[tuple[str, ...]] = (
    "org",
    "le",
    "sup",
    "emp",
    "mat",
    "po",
    "poi",
    "pr",
    "gr",
    "inv",
    "pay",
    "eml",
    "evt",
    "exc",
    "act",
    "aud",
)
MAX_LENGTH: Final[int] = 200
KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:org|le|sup|emp|mat|po|poi|pr|gr|inv|pay|eml|evt|exc|act|aud)\.[a-z0-9]+\.[A-Za-z0-9._@-]+$"
)
_SOURCE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+$")
_UNSAFE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9._@-]")


def make_key(prefix: str, source: str, natural: str) -> str:
    """The key for one object. Characters outside [A-Za-z0-9._@-] in the natural part become '-'."""
    if prefix not in PREFIXES:
        raise ValueError(f"unknown key prefix {prefix!r}")
    if not _SOURCE_RE.fullmatch(source):
        raise ValueError(f"bad key source {source!r}: lowercase letters and digits only")
    safe = _UNSAFE.sub("-", natural)
    if not safe:
        raise ValueError("the natural part of a key is empty")
    key = f"{prefix}.{source}.{safe}"
    if len(key) > MAX_LENGTH:
        raise ValueError(f"a key is at most {MAX_LENGTH} characters: {len(key)}")
    return key


def split_key(key: str) -> tuple[str, str, str]:
    """The (prefix, source, natural) of a key. An old colon-style key is an error."""
    if len(key) > MAX_LENGTH or not KEY_RE.fullmatch(key):
        raise ValueError(f"not a dot-separated ontology key: {key!r}")
    prefix, source, natural = key.split(".", 2)
    return prefix, source, natural
