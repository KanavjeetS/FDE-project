-- Phase 4, task 4.12: R1 three-way match (PHASE_4_PLAN section 3.2). One row per item that has a
-- visible, non-cancelled invoice at as_of. The invoice and goods-receipt ids (evidence) and the
-- open invoice a hold would target come from this same query: the spec's to_candidate has no
-- connection, so the r1_docs and open_invoice_targets lookups are folded in here.
-- Target: the latest visible SUBMITTED invoice of the item with outstanding > 0, by (posted_at, id).
WITH inv AS (
    SELECT po_item_id,
           sum(amount_eur) AS inv_sum,
           count(*) AS n_inv,
           max(posted_at) AS last_inv_at,
           array_agg(id ORDER BY id COLLATE "C") AS invoice_ids
    FROM ont.invoice
    WHERE status <> 'CANCELLED' AND posted_at <= %(as_of)s
    GROUP BY po_item_id
), gr AS (
    SELECT po_item_id,
           sum(value_eur) AS gr_sum,
           count(*) AS n_gr,
           count(value_eur) AS n_gr_valued,
           max(posted_at) AS last_gr_at,
           array_agg(id ORDER BY id COLLATE "C") AS gr_ids
    FROM ont.goods_receipt
    WHERE posted_at <= %(as_of)s
    GROUP BY po_item_id
), target AS (
    SELECT DISTINCT ON (po_item_id) po_item_id, id AS target_invoice_id
    FROM ont.invoice
    WHERE status = 'SUBMITTED' AND outstanding_eur > 0 AND posted_at <= %(as_of)s
    ORDER BY po_item_id, posted_at DESC, id COLLATE "C" DESC
)
SELECT f.item_id, f.po_id, f.supplier_id, f.src_system, f.flow_type, f.net_value_eur,
       inv.inv_sum, inv.n_inv, coalesce(gr.n_gr, 0) AS n_gr,
       CASE WHEN coalesce(gr.n_gr, 0) > 0 AND gr.n_gr_valued = gr.n_gr THEN gr.gr_sum
            ELSE f.net_value_eur END AS receipt_eur,
       inv.last_inv_at, gr.last_gr_at,
       inv.invoice_ids,
       coalesce(gr.gr_ids, '{}'::text[]) AS gr_ids,
       t.target_invoice_id
FROM feat.item_facts AS f
JOIN inv ON inv.po_item_id = f.item_id
LEFT JOIN gr ON gr.po_item_id = f.item_id
LEFT JOIN target AS t ON t.po_item_id = f.item_id
ORDER BY f.item_id COLLATE "C"
