-- Phase 4, task 4.14: R5 approval limit and split purchase orders (PHASE_4_PLAN section 3.6, L22).
-- One row per approved purchase order visible at as_of (po_c_at <= as_of, one value per PO from
-- feat.item_facts). The approver is joined with LEFT JOIN: a missing approver is a NULL id, and a
-- system actor is flagged. The split part pairs an eligible order b with its earliest partner a of
-- the same supplier and the same creator, within split_window_days of order date, where the two
-- together exceed the higher limit. Both orders must be within their own limit (L22).
WITH po_c AS (
    SELECT f.po_id, min(f.po_c_at) AS po_c_at
    FROM feat.item_facts AS f
    WHERE f.po_c_at IS NOT NULL
    GROUP BY f.po_id
), base AS (
    SELECT po.id AS po_id, po.supplier_id, po.approved_by_id, po.created_by_id,
           po.grand_total_eur, po.order_date, c.po_c_at,
           coalesce(e.is_system_actor, false) AS approver_system,
           e.approval_limit_eur
    FROM ont.purchase_order AS po
    JOIN po_c AS c ON c.po_id = po.id
    LEFT JOIN ont.employee AS e ON e.id = po.approved_by_id
    WHERE po.status = 'APPROVED'
      AND c.po_c_at <= %(as_of)s
), eligible AS (
    SELECT *
    FROM base
    WHERE approved_by_id IS NOT NULL
      AND NOT approver_system
      AND approval_limit_eur IS NOT NULL
      AND grand_total_eur <= approval_limit_eur
      AND created_by_id IS NOT NULL
), pairs AS (
    SELECT DISTINCT ON (b.po_id)
           b.po_id,
           a.po_id AS partner_id,
           a.grand_total_eur AS partner_total_eur,
           a.approval_limit_eur AS partner_limit_eur
    FROM eligible AS b
    JOIN eligible AS a
      ON a.supplier_id = b.supplier_id
     AND a.created_by_id = b.created_by_id
     AND (a.po_c_at, a.po_id) < (b.po_c_at, b.po_id)
     AND abs(b.order_date - a.order_date) <= %(split_window_days)s
    WHERE a.grand_total_eur + b.grand_total_eur > greatest(a.approval_limit_eur, b.approval_limit_eur)
    ORDER BY b.po_id, a.po_c_at, a.po_id COLLATE "C"
)
SELECT b.po_id, b.supplier_id, b.approved_by_id, b.approver_system, b.approval_limit_eur,
       b.grand_total_eur, b.order_date, b.po_c_at,
       p.partner_id, p.partner_total_eur, p.partner_limit_eur
FROM base AS b
LEFT JOIN pairs AS p ON p.po_id = b.po_id
ORDER BY b.po_id COLLATE "C"
