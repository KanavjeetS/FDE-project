"""The scoped database session for retrieval (PHASE_8_PLAN D5, D6, D13; task 8.7).

Every read of kl goes through scoped(): one transaction that runs as the reader role and carries
the caller's principals. Row policies (RLS) then decide which rows exist for that caller. No
principal or role is taken from a tool argument; the Scope comes from the verified token.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from ct_knowledge.auth import Scope

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
READER_ROLE: Final = "ct_kl_reader"
RELAXED_ORDER: Final = "relaxed_order"
DEFAULT_EF_SEARCH: Final = 40
DEFAULT_MAX_SCAN_TUPLES: Final = 20000


@contextmanager
def scoped(
    conn: Any,
    scope: Scope,
    *,
    vector_search: bool = True,
    ef_search: int = DEFAULT_EF_SEARCH,
    max_scan_tuples: int = DEFAULT_MAX_SCAN_TUPLES,
) -> Iterator[Any]:
    """A transaction as ct_kl_reader for this scope, yielding its cursor.

    scope.hash() runs first: an empty scope raises ValueError before any statement is sent.
    The settings are SET LOCAL, so they end with the transaction and never leak to the pool.
    """
    scope.hash()
    principals = ",".join(sorted(scope.principals))
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(f"SET LOCAL ROLE {READER_ROLE}")
        if vector_search:
            # These settings are independent and transaction-local: one statement instead of four
            # network round trips, after assuming the restricted role. Never reuse session settings.
            cur.execute(
                "SELECT set_config('ct.principals', %s, true), "
                "set_config('hnsw.ef_search', %s, true), "
                "set_config('hnsw.iterative_scan', %s, true), "
                "set_config('hnsw.max_scan_tuples', %s, true)",
                (principals, str(int(ef_search)), RELAXED_ORDER, str(int(max_scan_tuples))),
            )
        else:
            # Cache, metric and object reads do not use HNSW. Do not apply search-only GUCs to
            # these connections: an already-loaded older vector extension can reject unknown GUCs.
            cur.execute("SELECT set_config('ct.principals', %s, true)", (principals,))
        yield cur
