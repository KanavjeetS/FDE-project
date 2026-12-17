-- Phase 4, task 4.10: the Declare checks D1-D7 (PHASE_4_PLAN section 3.11, L25). BPI items only.
-- Only events visible at the clock count (occurred_at <= as_of). "Earlier" and "after" are strict on
-- occurred_at (L4). Each check keeps one row per item: its earliest offending event, so the key
-- (item_id, check_id) of feat.conformance_violation holds. Clock-dependent; the caller writes the rows.
-- Parameters: as_of; act_po_create and act_pr_create (role arrays); goods_receipt, clear_invoice,
-- record_invoice, delete_po_item (activity names of the BPI log, see declare.py).
WITH items AS (
    SELECT pi.id AS item_id, pi.flow_type
    FROM ont.po_item AS pi
    WHERE pi._src_system = 'bpi'
),
ev AS (
    SELECT i.item_id, pe.id AS event_id, pe.activity, pe.occurred_at
    FROM items AS i
    JOIN ont.event_object AS eo ON eo.object_key = i.item_id AND eo.qualifier = 'item'
    JOIN ont.process_event AS pe ON pe.id = eo.event_id
    WHERE pe.occurred_at <= %(as_of)s
),
first_po AS (
    SELECT item_id, min(occurred_at) AS po_at
    FROM ev
    WHERE activity = ANY(%(act_po_create)s::text[])
    GROUP BY item_id
),
first_delete AS (
    SELECT item_id, min(occurred_at) AS del_at
    FROM ev
    WHERE activity = %(delete_po_item)s
    GROUP BY item_id
),
d1 AS (
    -- D1 existence: no visible po_create event (all flows)
    SELECT i.item_id, 'D1'::text AS check_id,
           jsonb_build_object('po_create_visible', false) AS evidence
    FROM items AS i
    WHERE NOT EXISTS (SELECT 1 FROM first_po AS p WHERE p.item_id = i.item_id)
),
d2 AS (
    -- D2 precedence (THREE_WAY_*): a Clear Invoice with no earlier Record Goods Receipt
    SELECT DISTINCT ON (c.item_id) c.item_id, 'D2'::text AS check_id,
           jsonb_build_object(
               'clear_event_id', c.event_id,
               'clear_at', to_char(c.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM items AS i
    JOIN ev AS c ON c.item_id = i.item_id
    WHERE starts_with(i.flow_type, 'THREE_WAY_')
      AND c.activity = %(clear_invoice)s
      AND NOT EXISTS (
          SELECT 1 FROM ev AS g
          WHERE g.item_id = c.item_id
            AND g.activity = %(goods_receipt)s
            AND g.occurred_at < c.occurred_at
      )
    ORDER BY c.item_id, c.occurred_at, c.event_id COLLATE "C"
),
d3 AS (
    -- D3 precedence (THREE_WAY_INV_AFTER_GR): a Record Invoice Receipt with no earlier goods receipt
    SELECT DISTINCT ON (v.item_id) v.item_id, 'D3'::text AS check_id,
           jsonb_build_object(
               'invoice_event_id', v.event_id,
               'invoice_at', to_char(v.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM items AS i
    JOIN ev AS v ON v.item_id = i.item_id
    WHERE i.flow_type = 'THREE_WAY_INV_AFTER_GR'
      AND v.activity = %(record_invoice)s
      AND NOT EXISTS (
          SELECT 1 FROM ev AS g
          WHERE g.item_id = v.item_id
            AND g.activity = %(goods_receipt)s
            AND g.occurred_at < v.occurred_at
      )
    ORDER BY v.item_id, v.occurred_at, v.event_id COLLATE "C"
),
d4 AS (
    -- D4 absence (TWO_WAY): any Record Goods Receipt
    SELECT DISTINCT ON (g.item_id) g.item_id, 'D4'::text AS check_id,
           jsonb_build_object(
               'goods_receipt_event_id', g.event_id,
               'goods_receipt_at', to_char(g.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM items AS i
    JOIN ev AS g ON g.item_id = i.item_id
    WHERE i.flow_type = 'TWO_WAY'
      AND g.activity = %(goods_receipt)s
    ORDER BY g.item_id, g.occurred_at, g.event_id COLLATE "C"
),
d5 AS (
    -- D5 absence (CONSIGNMENT): any Record Invoice Receipt
    SELECT DISTINCT ON (v.item_id) v.item_id, 'D5'::text AS check_id,
           jsonb_build_object(
               'invoice_event_id', v.event_id,
               'invoice_at', to_char(v.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM items AS i
    JOIN ev AS v ON v.item_id = i.item_id
    WHERE i.flow_type = 'CONSIGNMENT'
      AND v.activity = %(record_invoice)s
    ORDER BY v.item_id, v.occurred_at, v.event_id COLLATE "C"
),
d6 AS (
    -- D6 precedence (all flows): a pr_create event that is not before the first po_create
    SELECT DISTINCT ON (r.item_id) r.item_id, 'D6'::text AS check_id,
           jsonb_build_object(
               'pr_event_id', r.event_id,
               'pr_at', to_char(r.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
               'po_create_at', to_char(p.po_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM ev AS r
    JOIN first_po AS p ON p.item_id = r.item_id
    WHERE r.activity = ANY(%(act_pr_create)s::text[])
      AND r.occurred_at >= p.po_at
    ORDER BY r.item_id, r.occurred_at, r.event_id COLLATE "C"
),
d7 AS (
    -- D7 not-succession (all flows): a Clear Invoice after a Delete Purchase Order Item
    SELECT DISTINCT ON (c.item_id) c.item_id, 'D7'::text AS check_id,
           jsonb_build_object(
               'clear_event_id', c.event_id,
               'clear_at', to_char(c.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
               'delete_at', to_char(d.del_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
           ) AS evidence
    FROM ev AS c
    JOIN first_delete AS d ON d.item_id = c.item_id
    WHERE c.activity = %(clear_invoice)s
      AND c.occurred_at > d.del_at
    ORDER BY c.item_id, c.occurred_at, c.event_id COLLATE "C"
)
SELECT v.item_id, v.check_id, v.evidence
FROM (
    SELECT * FROM d1
    UNION ALL SELECT * FROM d2
    UNION ALL SELECT * FROM d3
    UNION ALL SELECT * FROM d4
    UNION ALL SELECT * FROM d5
    UNION ALL SELECT * FROM d6
    UNION ALL SELECT * FROM d7
) AS v
ORDER BY v.item_id COLLATE "C", v.check_id COLLATE "C"
