-- Phase 4, task 4.14: R6 price raised after approval (PHASE_4_PLAN section 3.7). One row per item
-- with the price-change events that qualify: visible at as_of, prices and quantity known, after the
-- approval, and before the first goods receipt and the first invoice (a not-yet-visible receipt or
-- invoice is necessarily later, L5). The impact per event (cents) is computed in the spec, so the
-- per-event arrays come back in (occurred_at, id) order.
SELECT f.item_id, f.po_id, f.supplier_id, f.quantity,
       array_agg(pe.id ORDER BY pe.occurred_at, pe.id COLLATE "C") AS event_ids,
       array_agg(pe.occurred_at ORDER BY pe.occurred_at, pe.id COLLATE "C") AS occurred_ats,
       array_agg(pe.price_before_eur ORDER BY pe.occurred_at, pe.id COLLATE "C") AS before,
       array_agg(pe.price_after_eur ORDER BY pe.occurred_at, pe.id COLLATE "C") AS after
FROM feat.item_facts AS f
JOIN ont.event_object AS eo ON eo.object_key = f.item_id
JOIN ont.process_event AS pe ON pe.id = eo.event_id
WHERE pe.activity = ANY(%(act_price_change)s::text[])
  AND pe.occurred_at <= %(as_of)s
  AND pe.price_before_eur IS NOT NULL
  AND pe.price_after_eur IS NOT NULL
  AND f.quantity IS NOT NULL
  AND f.approval_first_at < pe.occurred_at
  AND (f.gr_first_at IS NULL OR pe.occurred_at < f.gr_first_at)
  AND (f.inv_first_at IS NULL OR pe.occurred_at < f.inv_first_at)
GROUP BY f.item_id, f.po_id, f.supplier_id, f.quantity
ORDER BY f.item_id COLLATE "C"
