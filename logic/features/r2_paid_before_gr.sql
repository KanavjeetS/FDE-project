-- Phase 4, task 4.12: R2 paid or unblocked before the goods receipt (PHASE_4_PLAN section 3.3).
-- One row per item whose first clearing is visible at as_of. value_eur is the item's non-cancelled
-- invoices posted by as_of (zero or none falls back to the net value). The first visible goods
-- receipt, when there is one, gives the evidence id.
SELECT f.item_id, f.po_id, f.supplier_id, f.flow_type, f.item_type, f.net_value_eur,
       coalesce(
           nullif((SELECT sum(i.amount_eur)
                   FROM ont.invoice AS i
                   WHERE i.po_item_id = f.item_id
                     AND i.status <> 'CANCELLED'
                     AND i.posted_at <= %(as_of)s), 0),
           f.net_value_eur) AS value_eur,
       f.clear_first_at, f.clear_first_ref, f.gr_first_at, g.id AS gr_id
FROM feat.item_facts AS f
LEFT JOIN LATERAL (
    SELECT gr.id
    FROM ont.goods_receipt AS gr
    WHERE gr.po_item_id = f.item_id AND gr.posted_at <= %(as_of)s
    ORDER BY gr.posted_at, gr.id COLLATE "C"
    LIMIT 1
) AS g ON true
WHERE f.clear_first_at IS NOT NULL AND f.clear_first_at <= %(as_of)s
ORDER BY f.item_id COLLATE "C"
