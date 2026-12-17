-- Phase 4, task 4.13: DQ1 data quality (PHASE_4_PLAN section 3.10). Two branches with the same
-- columns. EVENT_TS: items with a timestamp quality issue visible at as_of, and the item's visible
-- non-OK events (ids: at most 20, by (occurred_at, id); count: all of them). REUSED_ID: simulated
-- invoices whose source invoice id (the part of _src_record_id before the first dot) is shared
-- with another visible simulated invoice. The spec decides the worst visible quality (L3).
WITH ev AS (
    SELECT f.item_id, f.po_id, f.supplier_id, f.net_value_eur,
           f.pre2018_first_at, f.future_first_at, f.tied_first_at
    FROM feat.item_facts AS f
    WHERE f.pre2018_first_at <= %(as_of)s
       OR f.future_first_at <= %(as_of)s
       OR f.tied_first_at <= %(as_of)s
), bad AS (
    SELECT x.item_id,
           count(*) AS bad_event_count,
           (array_agg(x.event_id ORDER BY x.occurred_at, x.event_id COLLATE "C"))[1:20]
               AS bad_event_ids
    FROM (
        SELECT eo.object_key AS item_id, pe.id AS event_id, pe.occurred_at
        FROM ont.event_object AS eo
        JOIN ont.process_event AS pe ON pe.id = eo.event_id
        WHERE pe.ts_quality <> 'OK' AND pe.occurred_at <= %(as_of)s
    ) AS x
    GROUP BY x.item_id
), sim_inv AS (
    SELECT i.id AS invoice_id, pi.id AS item_id, pi.purchase_order_id AS po_id,
           i.supplier_id, i.amount_eur, i.posted_at,
           split_part(i._src_record_id, '.', 1) AS source_id
    FROM ont.invoice AS i
    JOIN ont.po_item AS pi ON pi.id = i.po_item_id
    WHERE i._src_system = 'sim' AND i.posted_at <= %(as_of)s
), reused AS (
    SELECT s.*
    FROM sim_inv AS s
    WHERE (SELECT count(*) FROM sim_inv AS t WHERE t.source_id = s.source_id) > 1
)
SELECT u.*
FROM (
SELECT 'EVENT_TS'::text AS kind,
       ev.item_id, ev.po_id, ev.supplier_id, ev.net_value_eur,
       ev.pre2018_first_at, ev.future_first_at, ev.tied_first_at,
       coalesce(bad.bad_event_ids, '{}'::text[]) AS bad_event_ids,
       coalesce(bad.bad_event_count, 0) AS bad_event_count,
       NULL::text AS invoice_id, NULL::numeric AS amount_eur,
       NULL::timestamptz AS posted_at, NULL::text AS source_id
FROM ev
LEFT JOIN bad ON bad.item_id = ev.item_id
UNION ALL
SELECT 'REUSED_ID'::text AS kind,
       r.item_id, r.po_id, r.supplier_id, NULL::numeric AS net_value_eur,
       NULL::timestamptz, NULL::timestamptz, NULL::timestamptz,
       NULL::text[] AS bad_event_ids, NULL::bigint AS bad_event_count,
       r.invoice_id, r.amount_eur, r.posted_at, r.source_id
FROM reused AS r
) AS u
ORDER BY u.kind, u.item_id COLLATE "C"
