-- Phase 4, task 4.12: R7 order without an approved requisition (PHASE_4_PLAN section 3.8, L23).
-- One row per item whose PO-create is visible at as_of. BPI: the requisition is linked to the item
-- (feat.item_facts pr_*). Simulated log: the requisitions linked to the purchase order; the counts
-- are taken against the item's create time, and only requisitions created by as_of are counted.
WITH sim AS (
    SELECT f.item_id,
           count(r.id) AS sim_visible,
           count(r.id) FILTER (WHERE r.status = 'APPROVED' AND r.created_at <= f.c_at)
               AS sim_approved_at_c,
           count(r.id) FILTER (WHERE r.status = 'REJECTED') AS sim_rejected,
           count(r.id) FILTER (WHERE r.created_at > f.c_at) AS sim_after_c,
           min(r.created_at) AS sim_first_created_at,
           array_agg(r.id ORDER BY r.id COLLATE "C") AS sim_pr_ids
    FROM feat.item_facts AS f
    JOIN ont.purchase_requisition AS r
      ON r.purchase_order_id = f.po_id AND r.created_at <= %(as_of)s
    WHERE f.src_system = 'sim' AND f.c_at IS NOT NULL AND f.c_at <= %(as_of)s
    GROUP BY f.item_id
)
SELECT f.item_id, f.po_id, f.supplier_id, f.src_system, f.net_value_eur,
       f.c_at, f.c_event, f.pr_id, f.pr_created_at, f.pr_status,
       coalesce(s.sim_visible, 0) AS sim_visible,
       coalesce(s.sim_approved_at_c, 0) AS sim_approved_at_c,
       coalesce(s.sim_rejected, 0) AS sim_rejected,
       coalesce(s.sim_after_c, 0) AS sim_after_c,
       s.sim_first_created_at,
       coalesce(s.sim_pr_ids, '{}'::text[]) AS sim_pr_ids
FROM feat.item_facts AS f
LEFT JOIN sim AS s ON s.item_id = f.item_id
WHERE f.c_at IS NOT NULL AND f.c_at <= %(as_of)s
ORDER BY f.item_id COLLATE "C"
