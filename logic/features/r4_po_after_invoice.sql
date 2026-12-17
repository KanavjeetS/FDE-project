-- Phase 4, task 4.12: R4 purchase order after the invoice (PHASE_4_PLAN section 3.5). One row per
-- item whose PO-create is visible at as_of and that has a vendor-invoice evidence time. The
-- before/after test, the day count and the quality routing are computed in the spec (L4, L5).
SELECT f.item_id, f.po_id, f.supplier_id, f.net_value_eur,
       f.c_at, f.c_event, f.r4_ev_at, f.r4_ev_ref, f.r4_ev_tsq
FROM feat.item_facts AS f
WHERE f.c_at IS NOT NULL AND f.c_at <= %(as_of)s AND f.r4_ev_at IS NOT NULL
ORDER BY f.item_id COLLATE "C"
