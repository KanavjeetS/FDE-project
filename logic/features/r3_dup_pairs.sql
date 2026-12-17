-- Phase 4, task 4.13: R3 duplicate invoice pairs (PHASE_4_PLAN section 3.4). One row per pair
-- (a earlier, b later). Two UNION ALL branches: SUPPLIER (same supplier) and ENTITY (different
-- supplier rows of the same legal entity). Visibility: posted_at <= as_of, not cancelled.
-- Number match: lower(btrim) equal, or equal digits without leading zeros, or trigram similarity
-- >= trigram_min (L7). Amount match: within amount_rel of the greater amount. Window: b within
-- window_days after a. number_exact / amount_exact are reported, the severity is decided in the spec.
WITH inv AS (
    SELECT i.id, i.supplier_id, s.legal_entity_id, i.amount_eur, i.posted_at, i.po_item_id,
           pi.purchase_order_id AS po_id,
           i.supplier_invoice_no AS raw_no,
           lower(btrim(i.supplier_invoice_no)) AS no_norm,
           ltrim(regexp_replace(i.supplier_invoice_no, '[^0-9]', '', 'g'), '0') AS no_digits
    FROM ont.invoice AS i
    JOIN ont.supplier AS s ON s.id = i.supplier_id
    JOIN ont.po_item AS pi ON pi.id = i.po_item_id
    WHERE i.status <> 'CANCELLED'
      AND i.posted_at <= %(as_of)s
      AND i.supplier_invoice_no IS NOT NULL
      AND i.amount_eur > 0
), pairs AS (
    SELECT 'SUPPLIER'::text AS basis,
           a.id AS a_id, a.posted_at AS a_posted_at, a.amount_eur AS a_amount_eur, a.raw_no AS a_no,
           b.id AS b_id, b.posted_at AS b_posted_at, b.amount_eur AS b_amount_eur, b.raw_no AS b_no,
           b.po_item_id AS b_item_id, b.po_id AS b_po_id, b.supplier_id AS b_supplier_id,
           (a.no_norm = b.no_norm) AS number_exact,
           (a.amount_eur = b.amount_eur) AS amount_exact,
           round(similarity(a.no_norm, b.no_norm)::numeric, 4) AS trigram,
           a.no_norm AS a_norm, b.no_norm AS b_norm, a.no_digits AS a_digits, b.no_digits AS b_digits,
           a.amount_eur AS a_amt, b.amount_eur AS b_amt
    FROM inv AS a
    JOIN inv AS b ON b.supplier_id = a.supplier_id
    UNION ALL
    SELECT 'ENTITY'::text AS basis,
           a.id, a.posted_at, a.amount_eur, a.raw_no,
           b.id, b.posted_at, b.amount_eur, b.raw_no,
           b.po_item_id, b.po_id, b.supplier_id,
           (a.no_norm = b.no_norm),
           (a.amount_eur = b.amount_eur),
           round(similarity(a.no_norm, b.no_norm)::numeric, 4),
           a.no_norm, b.no_norm, a.no_digits, b.no_digits,
           a.amount_eur, b.amount_eur
    FROM inv AS a
    JOIN inv AS b ON b.legal_entity_id = a.legal_entity_id AND b.supplier_id <> a.supplier_id
)
SELECT basis, a_id, a_posted_at, a_amount_eur, a_no,
       b_id, b_posted_at, b_amount_eur, b_no, b_item_id, b_po_id, b_supplier_id,
       number_exact, amount_exact, trigram
FROM pairs
WHERE (a_posted_at, a_id) < (b_posted_at, b_id)
  AND b_posted_at <= a_posted_at + make_interval(days => %(window_days)s)
  AND abs(a_amt - b_amt) <= %(amount_rel)s * greatest(a_amt, b_amt)
  AND (a_norm = b_norm
       OR (a_digits <> '' AND a_digits = b_digits)
       OR similarity(a_norm, b_norm) >= %(trigram_min)s)
ORDER BY b_id COLLATE "C", a_posted_at, a_id COLLATE "C"
