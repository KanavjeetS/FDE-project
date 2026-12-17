"""ont.event_object for the BPI log (Phase 3, task 3.8; spec section 7.3 and 7.2 step 3).

event_object has no content hash: one INSERT ... SELECT ... ON CONFLICT DO NOTHING writes the links
that are not there yet. Unchanged = candidates - inserted. The statement reads the context tables
built by sql.CTX_SQL (ctx_case, ctx_payment), so it must run in the same session after them.

Every event touches its item (poi), its order (po) and the supplier. A Record Goods Receipt event
touches its goods receipt, a Record Invoice Receipt event its invoice, and a Clear Invoice event
its payment and the invoice it pays, but only when a payment row exists (so no link points at a
missing object).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from ct_loader.runlog import TableCounts
from ct_loader.upsert import Cursor

EVENT_OBJECT_SQL: Final[str] = """
WITH cand AS (
    SELECT stg.ct_key('evt', 'bpi', e.event_id) AS event_key, e.event_id AS raw_id,
           stg.ct_key('poi', 'bpi', e.case_id) AS object_key, 'item' AS qualifier
    FROM stg.bpi_event AS e
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', e.event_id), e.event_id, c.po_key, 'order'
    FROM stg.bpi_event AS e
    JOIN ctx_case AS c ON c.case_id = e.case_id
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', e.event_id), e.event_id, c.sup_key, 'supplier'
    FROM stg.bpi_event AS e
    JOIN ctx_case AS c ON c.case_id = e.case_id
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', e.event_id), e.event_id,
           stg.ct_key('gr', 'bpi', e.event_id), 'goods_receipt'
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Record Goods Receipt'
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', e.event_id), e.event_id,
           stg.ct_key('inv', 'bpi', e.event_id), 'invoice'
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Record Invoice Receipt'
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', p.event_id), p.event_id,
           stg.ct_key('pay', 'bpi', p.event_id), 'payment'
    FROM ctx_payment AS p
    WHERE p.invoice_event_id IS NOT NULL
    UNION ALL
    SELECT stg.ct_key('evt', 'bpi', p.event_id), p.event_id,
           stg.ct_key('inv', 'bpi', p.invoice_event_id), 'invoice'
    FROM ctx_payment AS p
    WHERE p.invoice_event_id IS NOT NULL
), ins AS (
    INSERT INTO ont.event_object
        (event_id, object_key, qualifier, _src_system, _src_record_id, _load_id, _loaded_at)
    SELECT cand.event_key, cand.object_key, cand.qualifier, 'bpi', cand.raw_id,
           %(load_id)s, %(loaded_at)s
    FROM cand
    ON CONFLICT DO NOTHING
    RETURNING 1
)
SELECT (SELECT count(*) FROM cand), (SELECT count(*) FROM ins)
"""


@dataclass(frozen=True)
class _Pair:
    candidates: int
    inserted: int


def build_event_object(cur: Cursor, *, load_id: str, loaded_at: datetime) -> TableCounts:
    """Write the missing event-object links and count them (all BPI events, one statement)."""
    cur.execute(EVENT_OBJECT_SQL, {"load_id": load_id, "loaded_at": loaded_at})
    row = cur.fetchone()
    if row is None or not isinstance(row[0], int) or not isinstance(row[1], int):
        raise RuntimeError("the event_object statement returned no counts")
    pair = _Pair(candidates=row[0], inserted=row[1])
    return TableCounts(
        inserted=pair.inserted,
        updated=0,
        unchanged=pair.candidates - pair.inserted,
        stale=0,
    )
