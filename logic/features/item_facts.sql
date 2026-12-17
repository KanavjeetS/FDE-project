-- Phase 4, task 4.8: one row per ont.po_item (PHASE_4_PLAN section 3.1, L19). Clock-independent:
-- no as_of. The activity names of each role arrive as text[] parameters act_<role>, taken from
-- logic/config/activities.json. Every text tie-break uses COLLATE "C", so the result does not depend
-- on the database locale. The output columns are the feat.item_facts columns (migration 0011).
WITH ev AS (
    SELECT eo.object_key AS item_id, pe.id AS event_id, pe.activity, pe.occurred_at, pe.ts_quality
    FROM ont.event_object AS eo
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE eo.qualifier = 'item'
),
c_first AS (
    SELECT DISTINCT ON (item_id) item_id, event_id AS c_event, occurred_at AS c_at
    FROM ev
    WHERE activity = ANY(%(act_po_create)s::text[])
    ORDER BY item_id, occurred_at, event_id COLLATE "C"
),
approval AS (
    SELECT item_id, min(occurred_at) AS approval_first_at
    FROM ev
    WHERE activity = ANY(%(act_approval)s::text[])
    GROUP BY item_id
),
price AS (
    SELECT item_id, count(*)::integer AS n_price_change
    FROM ev
    WHERE activity = ANY(%(act_price_change)s::text[])
    GROUP BY item_id
),
quality AS (
    SELECT item_id,
           min(occurred_at) FILTER (WHERE ts_quality = 'PRE_2018') AS pre2018_first_at,
           min(occurred_at) FILTER (WHERE ts_quality = 'FUTURE') AS future_first_at,
           min(occurred_at) FILTER (WHERE ts_quality = 'TIED') AS tied_first_at
    FROM ev
    GROUP BY item_id
),
clear_candidates AS (
    SELECT item_id, occurred_at AS t, event_id AS ref
    FROM ev
    WHERE activity = ANY(%(act_clear)s::text[])
    UNION ALL
    SELECT i.po_item_id, p.cleared_at, p.id
    FROM ont.payment AS p
    JOIN ont.invoice AS i ON i.id = p.invoice_id
    WHERE i.status <> 'CANCELLED'
),
clear_first AS (
    SELECT DISTINCT ON (item_id) item_id, t AS clear_first_at, ref AS clear_first_ref
    FROM clear_candidates
    ORDER BY item_id, t, ref COLLATE "C"
),
gr_first AS (
    SELECT po_item_id AS item_id, min(posted_at) AS gr_first_at
    FROM ont.goods_receipt
    GROUP BY po_item_id
),
inv_first AS (
    SELECT po_item_id AS item_id, min(posted_at) AS inv_first_at
    FROM ont.invoice
    WHERE status <> 'CANCELLED'
    GROUP BY po_item_id
),
-- The invoice's own event: the earliest event linked with qualifier 'invoice' whose activity has
-- role invoice. An invoice with no such event keeps its posting time, takes its own id as the
-- reference and has a NULL quality (so R4 does not fire on it: evidence_ts_ok is false).
invoice_event AS (
    SELECT DISTINCT ON (eo.object_key) eo.object_key AS invoice_id, pe.id AS event_id, pe.ts_quality
    FROM ont.event_object AS eo
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE eo.qualifier = 'invoice'
      AND pe.activity = ANY(%(act_invoice)s::text[])
    ORDER BY eo.object_key, pe.occurred_at, pe.id COLLATE "C"
),
r4_candidates AS (
    SELECT item_id, occurred_at AS t, event_id AS ref, ts_quality AS tsq
    FROM ev
    WHERE activity = ANY(%(act_vendor_invoice)s::text[])
    UNION ALL
    SELECT i.po_item_id, i.posted_at, coalesce(ie.event_id, i.id), ie.ts_quality
    FROM ont.invoice AS i
    LEFT JOIN invoice_event AS ie ON ie.invoice_id = i.id
    WHERE i.status <> 'CANCELLED'
),
r4_first AS (
    SELECT DISTINCT ON (item_id) item_id, t AS r4_ev_at, ref AS r4_ev_ref, tsq AS r4_ev_tsq
    FROM r4_candidates
    ORDER BY item_id, t, ref COLLATE "C"
),
base AS (
    SELECT pi.id AS item_id,
           pi.purchase_order_id AS po_id,
           po.supplier_id,
           pi._src_system AS src_system,
           pi.flow_type,
           m.item_type,
           pi.spend_area,
           pi.net_value_eur,
           pi.quantity,
           pi.promised_date,
           c.c_event,
           c.c_at,
           po.order_date,
           a.approval_first_at,
           g.gr_first_at,
           n.inv_first_at,
           cf.clear_first_at,
           cf.clear_first_ref,
           r4.r4_ev_at,
           r4.r4_ev_ref,
           r4.r4_ev_tsq,
           q.pre2018_first_at,
           q.future_first_at,
           q.tied_first_at,
           pr.id AS pr_id,
           pr.created_at AS pr_created_at,
           pr.status AS pr_status,
           coalesce(p.n_price_change, 0) AS n_price_change
    FROM ont.po_item AS pi
    JOIN ont.purchase_order AS po ON po.id = pi.purchase_order_id
    LEFT JOIN ont.material AS m ON m.id = pi.material_id
    LEFT JOIN c_first AS c ON c.item_id = pi.id
    LEFT JOIN approval AS a ON a.item_id = pi.id
    LEFT JOIN price AS p ON p.item_id = pi.id
    LEFT JOIN quality AS q ON q.item_id = pi.id
    LEFT JOIN gr_first AS g ON g.item_id = pi.id
    LEFT JOIN inv_first AS n ON n.item_id = pi.id
    LEFT JOIN clear_first AS cf ON cf.item_id = pi.id
    LEFT JOIN r4_first AS r4 ON r4.item_id = pi.id
    LEFT JOIN ont.purchase_requisition AS pr ON pr.po_item_id = pi.id
)
SELECT item_id, po_id, supplier_id, src_system, flow_type, item_type, spend_area,
       net_value_eur, quantity, promised_date,
       c_at, c_event,
       -- po_c_at: the earliest create of the PO's items; else the order date at 00:00 UTC
       coalesce(min(c_at) OVER (PARTITION BY po_id),
                (order_date::timestamp AT TIME ZONE 'UTC')) AS po_c_at,
       approval_first_at, gr_first_at, inv_first_at,
       clear_first_at, clear_first_ref,
       r4_ev_at, r4_ev_ref, r4_ev_tsq,
       pre2018_first_at, future_first_at, tied_first_at,
       pr_id, pr_created_at, pr_status,
       n_price_change
FROM base
ORDER BY item_id COLLATE "C"
