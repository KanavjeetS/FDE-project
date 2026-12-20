"""Shared helpers for the knowledge benchmark (PHASE_8_PLAN section 4, task 8.9).

The functions here are pure (no database, no model), so the offline tests can call them.

Expected answers are DOC-NNNNNN ids and, for structured questions, a EUR value. The index keys each
document by content hash, so build_doc_map gives every hash its DOC id: the id in a location URI
when
there is one, otherwise the header of the corpus file with the same sha256. Hard negatives
(DOC-HN-...) and unmatched copies keep their hash as the key, so they never match an expected id.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Final

from ct_dataplane.db import REPO_ROOT
from ct_knowledge.auth import Claims, Scope, UserAccess, resolve_scope

ENTERPRISE_ROOT: Final[Path] = REPO_ROOT / "data" / "raw" / "enterprise"
QUESTIONS_PATH: Final[Path] = ENTERPRISE_ROOT / "questions.jsonl"
KEYCLOAK_USERS_PATH: Final[Path] = REPO_ROOT / "infra" / "keycloak" / "ct-test-users.json"
EVIDENCE_DIR: Final[Path] = REPO_ROOT / "docs" / "evidence" / "gate8"
BUILD_DIR: Final[Path] = REPO_ROOT / "build" / "kl-bench"
BENCH_USERS: Final[tuple[str, ...]] = ("ct-admin", "ct-ap-clerk", "ct-buyer", "ct-analyst")
WARM_QUESTIONS: Final[frozenset[str]] = frozenset({"Q01", "Q02", "Q03", "Q04", "Q05"})
K: Final = 10
POOL: Final = 50
CENT: Final = Decimal("0.01")
DOC_TEXT_RE: Final = re.compile(r"\bDOC-(\d{6})\b")
DOC_HEADER_RE: Final = re.compile(rb"Doc:\s*(DOC-\d{6})\b")
EUR_RE: Final = re.compile(r"EUR\s*([0-9][0-9,]*(?:\.[0-9]+)?)")
VENDOR_RE: Final = re.compile(r"vendorID_(\d+)", re.IGNORECASE)
SIDECARS: Final = frozenset({"acl.jsonl", "questions.jsonl"})


@dataclass(frozen=True)
class Question:
    """One row of questions.jsonl: the text, the kind, the expected answer and who may see it."""

    id: str
    text: str
    kind: str
    expected_docs: tuple[str, ...]
    expected_value: Decimal | None
    allowed: frozenset[str]
    denied: frozenset[str]


def load_questions(path: Path = QUESTIONS_PATH) -> list[Question]:
    """The question set, in file order. The value is quantised to cents."""
    questions: list[Question] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        value = raw.get("expected_value")
        questions.append(
            Question(
                id=str(raw["id"]),
                text=str(raw["question"]),
                kind=str(raw["kind"]),
                expected_docs=tuple(str(doc) for doc in raw.get("expected_doc_ids") or []),
                expected_value=None
                if value is None
                else Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP),
                allowed=frozenset(raw["users"]["allowed"]),
                denied=frozenset(raw["users"]["denied"]),
            )
        )
    return questions


def scope_for(username: str, users: Mapping[str, UserAccess]) -> Scope:
    """The scope the server builds for a verified identity with these realm roles and groups."""
    access = users[username]
    return resolve_scope(Claims(username=username, roles=access.roles), access.groups)


def password_envs(path: Path = KEYCLOAK_USERS_PATH) -> dict[str, str]:
    """username -> the name of the env var that holds its test password (names only, no values)."""
    document = json.loads(path.read_text(encoding="utf-8"))
    return {str(user["username"]): str(user["passwordEnv"]) for user in document["users"]}


def build_doc_map(
    locations: Iterable[tuple[str, str]], root: Path = ENTERPRISE_ROOT
) -> dict[str, str]:
    """content hash -> DOC id. Locations are (content_hash, source_uri) rows from
    kl.doc_location."""
    mapping: dict[str, str] = {}
    for content_hash, uri in locations:
        found = DOC_TEXT_RE.search(uri)
        if found is not None:
            mapping.setdefault(content_hash, f"DOC-{found.group(1)}")
    if not root.is_dir():
        return mapping
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in SIDECARS:
            continue
        parts = path.relative_to(root).parts
        if parts[0] == "db" or "delta" in parts:
            continue
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest in mapping:
            continue
        name_match = DOC_TEXT_RE.search(path.name)
        if name_match is not None:
            mapping[digest] = f"DOC-{name_match.group(1)}"
            continue
        header = DOC_HEADER_RE.search(data)
        if header is not None:
            mapping[digest] = header.group(1).decode("ascii")
    return mapping


def doc_key(content_hash: str, doc_map: Mapping[str, str]) -> str:
    """The document a hit belongs to: its DOC id when known, else a key that matches nothing."""
    return doc_map.get(content_hash, f"hash:{content_hash}")


def vendor_key(text: str) -> str | None:
    """The vendor code in a question as it reads in document text: vendor_0457."""
    found = VENDOR_RE.search(text)
    return None if found is None else f"vendor_{found.group(1)}"


def naive_total(texts: Sequence[str], question: str) -> Decimal:
    """The baseline answer with no SQL path: sum the EUR amounts in the passages that name the
    vendor.

    Only the passages returned are summed, so the total is as short as the top-k list.
    """
    key = vendor_key(question)
    total = Decimal("0")
    for text in texts:
        if key is not None and key not in text.replace("\\", "").lower():
            continue
        for raw in EUR_RE.findall(text.replace("\\", "")):
            total += Decimal(raw.replace(",", ""))
    return total.quantize(CENT, rounding=ROUND_HALF_UP)


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile, rounded to microseconds. None when there are no samples."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return round(ordered[rank - 1], 3)


def mean(values: Sequence[float]) -> float | None:
    """Mean rounded to four places, or None for an empty list."""
    if not values:
        return None
    return round(sum(values) / len(values), 4)
