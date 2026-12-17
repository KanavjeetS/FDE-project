-- Phase 4, task 4.13: R8 paid after the due date (PHASE_4_PLAN section 3.9). One row per invoice
-- with a visible payment (cleared_at <= as_of). late_days is the largest (cleared date (UTC) minus
-- due date) over its payments. evidence_at is the cleared time of the first payment with that
-- largest value; payment_ids lists the late payments (days > 0).
WITH cleared AS (
    SELECT p.id AS payment_id, i.id AS invoice_id, i.po_item_id, pi.purchase_order_id AS po_id,
           i.supplier_id, i.amount_eur, i.due_date, p.cleared_at,
           (p.cleared_at AT TIME ZONE 'UTC')::date - i.due_date AS days_late
    FROM ont.payment AS p
    JOIN ont.invoice AS i ON i.id = p.invoice_id
    JOIN ont.po_item AS pi ON pi.id = i.po_item_id
    WHERE p.cleared_at <= %(as_of)s
      AND i.status <> 'CANCELLED'
      AND i.due_date IS NOT NULL
)
SELECT c.invoice_id, c.po_item_id, c.po_id, c.supplier_id, c.amount_eur, c.due_date,
       max(c.days_late) AS late_days,
       (array_agg(c.cleared_at ORDER BY c.days_late DESC, c.cleared_at, c.payment_id COLLATE "C"))[1]
           AS evidence_at,
       coalesce(
           array_agg(c.payment_id ORDER BY c.payment_id COLLATE "C") FILTER (WHERE c.days_late > 0),
           '{}'::text[]) AS payment_ids
FROM cleared AS c
GROUP BY c.invoice_id, c.po_item_id, c.po_id, c.supplier_id, c.amount_eur, c.due_date
ORDER BY c.invoice_id COLLATE "C"
