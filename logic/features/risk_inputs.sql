-- Phase 4, task 4.17: the supplier risk inputs at the clock (PHASE_4_PLAN section 3.12, L26).
-- One row per supplier. Every count is visible at :as_of (an event or a document whose time is
-- <= as_of). The raw counts (e = events, n = opportunities) feed the rate factors; the population
-- rates m, the smoothing, the factor scores and the contributions are computed in Python
-- (ct_logic/risk.py), so the arithmetic is tested without a database. The median lead ratio is
-- computed here: per item lead = goods receipt - order, area median over all suppliers (NULL area or
-- an absent area median falls back to the global median), and only where that median is > 0.
-- Parameters: as_of, act_debit_memo, act_price_change, act_cancel, act_payment_block (role arrays of
-- logic/config/activities.json).
WITH RECURSIVE leads AS (
    SELECT f.item_id, f.supplier_id, f.spend_area,
           EXTRACT(EPOCH FROM (f.gr_first_at - f.c_at)) / 86400.0 AS lead_days
    FROM feat.item_facts AS f
    WHERE f.c_at IS NOT NULL AND f.c_at <= %(as_of)s
      AND f.gr_first_at IS NOT NULL AND f.gr_first_at <= %(as_of)s
      AND f.gr_first_at >= f.c_at
),
area_median AS (
    SELECT spend_area,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days) AS median
    FROM leads
    WHERE spend_area IS NOT NULL
    GROUP BY spend_area
),
global_median AS (
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_days) AS median
    FROM leads
),
ratios AS (
    SELECT l.supplier_id,
           l.lead_days / COALESCE(a.median, g.median) AS ratio
    FROM leads AS l
    LEFT JOIN area_median AS a ON a.spend_area = l.spend_area
    CROSS JOIN global_median AS g
    WHERE COALESCE(a.median, g.median) > 0
),
lead_stats AS (
    SELECT supplier_id,
           count(*) AS lead_n,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY ratio) AS ratio_median
    FROM ratios
    GROUP BY supplier_id
),
items AS (
    SELECT f.item_id, f.supplier_id, f.flow_type, f.promised_date, f.gr_first_at, f.inv_first_at
    FROM feat.item_facts AS f
    WHERE f.c_at IS NOT NULL AND f.c_at <= %(as_of)s
),
item_counts AS (
    SELECT supplier_id,
           count(*) AS items,
           count(*) FILTER (
               WHERE gr_first_at IS NOT NULL AND gr_first_at <= %(as_of)s
                 AND promised_date IS NOT NULL
           ) AS late_n,
           count(*) FILTER (
               WHERE gr_first_at IS NOT NULL AND gr_first_at <= %(as_of)s
                 AND promised_date IS NOT NULL AND gr_first_at::date > promised_date
           ) AS late_e,
           count(*) FILTER (
               WHERE starts_with(flow_type, 'THREE_WAY_')
                 AND inv_first_at IS NOT NULL AND inv_first_at <= %(as_of)s
                 AND gr_first_at IS NOT NULL AND gr_first_at <= %(as_of)s
           ) AS mismatch_n
    FROM items
    GROUP BY supplier_id
),
item_events AS (
    SELECT eo.object_key AS item_id,
           bool_or(pe.activity = ANY(%(act_debit_memo)s::text[])) AS debit,
           bool_or(pe.activity = ANY(%(act_price_change)s::text[])) AS price,
           bool_or(pe.activity = ANY(%(act_cancel)s::text[])) AS cancel,
           bool_or(pe.activity = ANY(%(act_payment_block)s::text[])) AS block
    FROM ont.event_object AS eo
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE eo.qualifier = 'item' AND pe.occurred_at <= %(as_of)s
    GROUP BY eo.object_key
),
event_counts AS (
    SELECT i.supplier_id,
           count(*) FILTER (WHERE e.debit) AS debit_memo_e,
           count(*) FILTER (WHERE e.price) AS price_change_e,
           count(*) FILTER (WHERE e.cancel) AS cancellation_e,
           count(*) FILTER (WHERE e.block) AS payment_block_e
    FROM items AS i
    LEFT JOIN item_events AS e ON e.item_id = i.item_id
    GROUP BY i.supplier_id
),
exception_counts AS (
    -- ops.exception_detail carries the supplier of every exception; the state is ont.exception's.
    SELECT d.supplier_id,
           count(*) FILTER (WHERE d.rule_id = 'R1') AS mismatch_e,
           count(*) FILTER (WHERE d.rule_id = 'R3') AS duplicate_e,
           count(*) FILTER (WHERE d.rule_id = 'R4') AS after_the_fact_e
    FROM ops.exception_detail AS d
    JOIN ont.exception AS x ON x.id = d.exception_id
    WHERE x.status <> 'RESOLVED' AND d.supplier_id IS NOT NULL
    GROUP BY d.supplier_id
),
invoice_counts AS (
    SELECT supplier_id, count(*) AS invoices
    FROM ont.invoice
    WHERE posted_at <= %(as_of)s AND status <> 'CANCELLED'
    GROUP BY supplier_id
),
chain(supplier_id, ancestor_id) AS (
    SELECT s.id, le.parent_id
    FROM ont.supplier AS s
    JOIN ont.legal_entity AS le ON le.id = s.legal_entity_id
    WHERE le.parent_id IS NOT NULL
    UNION
    SELECT c.supplier_id, le.parent_id
    FROM chain AS c
    JOIN ont.legal_entity AS le ON le.id = c.ancestor_id
    WHERE le.parent_id IS NOT NULL
),
ancestor_counts AS (
    SELECT supplier_id, count(DISTINCT ancestor_id) AS ancestors
    FROM chain
    GROUP BY supplier_id
)
SELECT s.id AS supplier_id,
       COALESCE(ls.lead_n, 0) AS lead_n,
       ls.ratio_median AS lead_ratio_median,
       COALESCE(ic.items, 0) AS items,
       COALESCE(ic.late_e, 0) AS late_share_e,
       COALESCE(ic.late_n, 0) AS late_share_n,
       COALESCE(xc.mismatch_e, 0) AS mismatch_e,
       COALESCE(ic.mismatch_n, 0) AS mismatch_n,
       COALESCE(xc.duplicate_e, 0) AS duplicate_e,
       COALESCE(inv.invoices, 0) AS duplicate_n,
       COALESCE(ec.debit_memo_e, 0) AS debit_memo_e,
       COALESCE(ic.items, 0) AS debit_memo_n,
       COALESCE(ec.price_change_e, 0) AS price_change_e,
       COALESCE(ic.items, 0) AS price_change_n,
       COALESCE(ec.cancellation_e, 0) AS cancellation_e,
       COALESCE(ic.items, 0) AS cancellation_n,
       COALESCE(ec.payment_block_e, 0) AS payment_block_e,
       COALESCE(ic.items, 0) AS payment_block_n,
       COALESCE(xc.after_the_fact_e, 0) AS after_the_fact_e,
       COALESCE(ic.items, 0) AS after_the_fact_n,
       le.id AS legal_entity_id,
       le.status AS le_status,
       le.jurisdiction AS jurisdiction,
       parent.jurisdiction AS parent_jurisdiction,
       (le.parent_id IS NOT NULL) AS has_parent,
       le.reporting_exceptions AS reporting_exceptions,
       COALESCE(ac.ancestors, 0) AS ancestors
FROM ont.supplier AS s
LEFT JOIN ont.legal_entity AS le ON le.id = s.legal_entity_id
LEFT JOIN ont.legal_entity AS parent ON parent.id = le.parent_id
LEFT JOIN lead_stats AS ls ON ls.supplier_id = s.id
LEFT JOIN item_counts AS ic ON ic.supplier_id = s.id
LEFT JOIN event_counts AS ec ON ec.supplier_id = s.id
LEFT JOIN exception_counts AS xc ON xc.supplier_id = s.id
LEFT JOIN invoice_counts AS inv ON inv.supplier_id = s.id
LEFT JOIN ancestor_counts AS ac ON ac.supplier_id = s.id
ORDER BY s.id COLLATE "C"
