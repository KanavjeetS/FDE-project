-- Phase 4, task 4.8: the input fingerprint behind feat.build (PHASE_4_PLAN section 7.1, 4.8).
-- One row per input: (table_name, row count, sum over rows of a 60-bit value). For the object
-- tables the value comes from _ont_hash, so the sum changes when any row's hash changes. For
-- process_event the price columns are hashed as well, because _ont_hash does not cover them. For
-- event_object there is no hash column, so the link key itself is hashed. ont.external_id has no
-- hash column and no feature reads it, so it is left out.
-- ont.supplier (risk_score, written by the risk step) and ont.exception (written by the exception
-- writer) are left out: the logic layer writes them, so including them would rebuild the features
-- after every run. The features read no column of either table except the supplier id.
-- The caller turns the rows into a SHA-256 with features.fingerprint_from_rows.
SELECT 'organization' AS table_name, count(*) AS n,
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0) AS s
FROM ont.organization
UNION ALL
SELECT 'legal_entity', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.legal_entity
UNION ALL
SELECT 'employee', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.employee
UNION ALL
SELECT 'material', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.material
UNION ALL
SELECT 'purchase_order', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.purchase_order
UNION ALL
SELECT 'po_item', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.po_item
UNION ALL
SELECT 'purchase_requisition', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.purchase_requisition
UNION ALL
SELECT 'goods_receipt', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.goods_receipt
UNION ALL
SELECT 'invoice', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.invoice
UNION ALL
SELECT 'payment', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.payment
UNION ALL
SELECT 'email', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.email
UNION ALL
SELECT 'action', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.action
UNION ALL
SELECT 'audit_record', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.audit_record
UNION ALL
SELECT 'process_event', count(*),
       coalesce(sum(('x' || substr(_ont_hash, 1, 15))::bit(60)::bigint), 0)
FROM ont.process_event
UNION ALL
SELECT 'process_event_price', count(*),
       coalesce(sum(('x' || substr(md5(coalesce(price_before_eur::text, '') || '|'
                                       || coalesce(price_after_eur::text, '')), 1, 15))::bit(60)::bigint), 0)
FROM ont.process_event
UNION ALL
SELECT 'event_object', count(*),
       coalesce(sum(('x' || substr(md5(event_id || '|' || object_key || '|' || qualifier), 1, 15))::bit(60)::bigint), 0)
FROM ont.event_object
