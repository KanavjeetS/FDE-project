"""Answer caches keyed by permission scope and data version (PHASE_8_PLAN D9; task 8.7).

Exact: (scope hash, data version, normalised question). Semantic: the same scope and version, a
question without an id or a number (so "on hold for V0042" never matches "V0043"), and a cosine of
at least 0.95. Scope is the hash of the caller's principals (auth.Scope.hash), which equals
kl.current_scope_hash() in the database, so the RLS policy on kl.answer_cache admits only the
caller's own
rows only. A change of data version makes every older row unreachable; the pipeline deletes them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from ct_knowledge.auth import Scope

SEMANTIC_THRESHOLD: Final = 0.95
ENTITY: Final = re.compile(r"\d|\b(?:sup|po|inv)\.", re.IGNORECASE)
TRAILING: Final = re.compile(r"[\s?!.]+$")

EXACT_SQL = """
SELECT answer FROM kl.answer_cache
WHERE scope_hash = %s AND data_version = %s AND question_norm = %s
"""

SEMANTIC_SQL = """
SELECT answer, 1 - (question_vec <=> %s::vector) AS similarity
FROM kl.answer_cache
WHERE scope_hash = %s AND data_version = %s AND NOT has_entity AND question_vec IS NOT NULL
ORDER BY question_vec <=> %s::vector
LIMIT 1
"""

PUT_SQL = """
INSERT INTO kl.answer_cache (scope_hash, data_version, question_norm, question_vec, answer,
                             has_entity)
SELECT %s, %s, %s, %s::vector, %s::jsonb, %s
WHERE NOT EXISTS (
    SELECT 1 FROM kl.answer_cache
    WHERE scope_hash = %s AND data_version = %s AND question_norm = %s
)
"""

VERSION_SQL = "SELECT version FROM kl.data_version WHERE id = 1"


def normalise(question: str) -> str:
    """Lower case, single spaces, no final punctuation: the key of the exact cache."""
    return " ".join(TRAILING.sub("", question.strip().lower()).split())


def has_entity(question: str) -> bool:
    """True when the question names an id (sup., po., inv.) or contains a number."""
    return ENTITY.search(question) is not None


def _literal(vector: Sequence[float] | None) -> str | None:
    if vector is None:
        return None
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def data_version(cur: Any) -> int:
    """The current data version. 0 before any ingest."""
    cur.execute(VERSION_SQL)
    row = cur.fetchone()
    return int(row[0]) if row else 0


def get_exact(cur: Any, scope: Scope, question: str, version: int) -> dict[str, Any] | None:
    """The cached answer for this scope, version and question, or None."""
    cur.execute(EXACT_SQL, (scope.hash(), version, normalise(question)))
    row = cur.fetchone()
    return dict(row[0]) if row else None


def get_semantic(
    cur: Any,
    scope: Scope,
    vector: Sequence[float],
    version: int,
    *,
    threshold: float = SEMANTIC_THRESHOLD,
) -> dict[str, Any] | None:
    """The nearest cached answer without entities, when it is at least `threshold` similar."""
    literal = _literal(vector)
    cur.execute(SEMANTIC_SQL, (literal, scope.hash(), version, literal))
    row = cur.fetchone()
    if row is None or float(row[1]) < threshold:
        return None
    return dict(row[0])


def put(
    cur: Any,
    scope: Scope,
    question: str,
    version: int,
    answer: Mapping[str, object],
    *,
    vector: Sequence[float] | None = None,
) -> None:
    """Store an answer once for this scope and version. A second put of the same key is a no-op."""
    norm = normalise(question)
    payload = json.dumps(dict(answer), sort_keys=True)
    cur.execute(
        PUT_SQL,
        (
            scope.hash(),
            version,
            norm,
            _literal(vector),
            payload,
            has_entity(question),
            scope.hash(),
            version,
            norm,
        ),
    )
