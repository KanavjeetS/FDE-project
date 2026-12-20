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
        cur.execute("SELECT set_config('ct.principals', %s, true)", (principals,))
        cur.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(int(ef_search)),))
        cur.execute("SELECT set_config('hnsw.iterative_scan', %s, true)", (RELAXED_ORDER,))
        cur.execute(
            "SELECT set_config('hnsw.max_scan_tuples', %s, true)",
            (str(int(max_scan_tuples)),),
        )
        yield cur
