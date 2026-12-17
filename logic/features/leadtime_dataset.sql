-- Phase 4, task 4.11: the population of the lead-time model (PHASE_4_PLAN section 3.13). BPI items
-- with a THREE_WAY_* or CONSIGNMENT flow, no cancel event, a create event whose timestamp quality is
-- OK, created on or after the earliest parameter. Clock-independent: the 180-day window, the exclusion
-- reasons and the supplier history are applied in Python (leadtime/dataset.py), so each reason is
-- counted there. Parameters: act_cancel (role array), goods_receipt (activity name), earliest.
WITH base AS (
    SELECT f.item_id, f.po_id, f.supplier_id, f.flow_type, f.spend_area, f.net_value_eur,
           f.promised_date, f.c_at, f.gr_first_at
    FROM feat.item_facts AS f
    JOIN ont.process_event AS pc ON pc.id = f.c_event AND pc.ts_quality = 'OK'
    WHERE f.src_system = 'bpi'
      AND (starts_with(f.flow_type, 'THREE_WAY_') OR f.flow_type = 'CONSIGNMENT')
      AND f.c_at >= %(earliest)s
      AND NOT EXISTS (
          SELECT 1
          FROM ont.event_object AS eo
          JOIN ont.process_event AS pe ON pe.id = eo.event_id
          WHERE eo.qualifier = 'item'
            AND eo.object_key = f.item_id
            AND pe.activity = ANY(%(act_cancel)s::text[])
      )
),
gr_first_event AS (
    -- The quality of the first goods receipt event decides whether its lead is usable (L4, 3.13).
    SELECT DISTINCT ON (eo.object_key) eo.object_key AS item_id, pe.ts_quality AS gr_ev_tsq
    FROM ont.event_object AS eo
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE eo.qualifier = 'item'
      AND pe.activity = %(goods_receipt)s
    ORDER BY eo.object_key, pe.occurred_at, pe.id COLLATE "C"
)
SELECT b.item_id, b.supplier_id, b.flow_type, b.spend_area, po.doc_type, b.net_value_eur,
       b.promised_date, b.c_at, b.gr_first_at, g.gr_ev_tsq
FROM base AS b
JOIN ont.purchase_order AS po ON po.id = b.po_id
LEFT JOIN gr_first_event AS g ON g.item_id = b.item_id
ORDER BY b.item_id COLLATE "C"
