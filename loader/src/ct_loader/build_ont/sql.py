"""The set-based SQL of the BPI ontology build (Phase 3, task 3.8; spec section 7.3 and 7.4).

Every value the build writes is computed here, in SQL, from stg (and from the existing ont row for
the carried columns, section 7.1). Python only hashes the rows. The statements take no parameters
except the load id and time of event_object (links.py), and no value is ever formatted into them:
the only literals are the constants of this module (organization key, flow types, key prefixes).

CTX_SQL builds the context temp tables once per session (ON COMMIT PRESERVE ROWS). Every window and
DISTINCT ON orders ties by event_id, so the result is the same on every run (spec section 0).
"""

# The SQL text is kept one clause per line, as written in the spec, so long lines are allowed here.
# ruff: noqa: E501

from __future__ import annotations

from typing import Final

from ct_loader.build_ont.types import FLOW_TYPE

ORG_LITERAL: Final[str] = "'org.ct.main'"

_FLOW_CASE: Final[str] = (
    "CASE c.item_category "
    + " ".join(f"WHEN '{category}' THEN '{flow}'" for category, flow in FLOW_TYPE.items())
    + " END"
)

CTX_SQL: Final[tuple[str, ...]] = (
    # One row per BPI case: the case's first Create Purchase Order Item event (else its first event),
    # its first Create Purchase Requisition Item event and whether it was deleted. Money is rounded here.
    "DROP TABLE IF EXISTS pg_temp.ctx_case",
    """
CREATE TEMP TABLE ctx_case ON COMMIT PRESERVE ROWS AS
WITH po_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.event_id, e.occurred_at, e.user_code, e.net_worth_eur
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Create Purchase Order Item'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), any_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.event_id, e.occurred_at, e.user_code, e.net_worth_eur
    FROM stg.bpi_event AS e
    ORDER BY e.case_id, e.occurred_at, e.event_id
), pr_ev AS (
    SELECT DISTINCT ON (e.case_id) e.case_id, e.event_id, e.occurred_at, e.user_code
    FROM stg.bpi_event AS e
    WHERE e.activity = 'Create Purchase Requisition Item'
    ORDER BY e.case_id, e.occurred_at, e.event_id
), deleted AS (
    SELECT DISTINCT e.case_id FROM stg.bpi_event AS e WHERE e.activity = 'Delete Purchase Order Item'
), base AS (
    SELECT c.case_id, c.company, c.purchasing_document, c.vendor, c.document_type, c.item_type,
           c.item_category, c.spend_area_text,
           CASE WHEN c.spend_area_text IS NOT NULL THEN
               coalesce(c.item_type, '') || '|' || coalesce(c.spend_area_text, '') || '|'
               || coalesce(c.sub_spend_area_text, '') || '|' || coalesce(c.spend_classification_text, '')
           END AS mat_text,
           CASE WHEN po_ev.event_id IS NOT NULL THEN po_ev.net_worth_eur ELSE any_ev.net_worth_eur END AS net_worth,
           coalesce(po_ev.event_id, any_ev.event_id) AS po_create_event,
           coalesce(po_ev.occurred_at, any_ev.occurred_at) AS po_create_at,
           coalesce(po_ev.user_code, any_ev.user_code) AS po_create_user,
           pr_ev.event_id AS pr_create_event,
           pr_ev.occurred_at AS pr_create_at,
           pr_ev.user_code AS pr_create_user,
           (deleted.case_id IS NOT NULL) AS deleted
    FROM stg.bpi_case AS c
    JOIN any_ev ON any_ev.case_id = c.case_id
    LEFT JOIN po_ev ON po_ev.case_id = c.case_id
    LEFT JOIN pr_ev ON pr_ev.case_id = c.case_id
    LEFT JOIN deleted ON deleted.case_id = c.case_id
)
SELECT b.case_id, b.company, b.purchasing_document, b.vendor, b.document_type, b.item_type,
       b.item_category, b.spend_area_text, b.mat_text,
       CASE WHEN b.mat_text IS NOT NULL THEN
           stg.ct_key('mat', 'bpi', left(encode(sha256(convert_to(b.mat_text, 'UTF8')), 'hex'), 16))
       END AS mat_key,
       stg.ct_key('poi', 'bpi', b.case_id) AS poi_key,
       stg.ct_key('po', 'bpi', b.company || '.' || b.purchasing_document) AS po_key,
       stg.ct_key('sup', 'bpi', b.vendor) AS sup_key,
       round(b.net_worth, 2) AS net_value_eur,
       b.po_create_event, b.po_create_at, b.po_create_user,
       b.pr_create_event, b.pr_create_at, b.pr_create_user,
       b.deleted
FROM base AS b
""",
    "CREATE INDEX ctx_case_id_idx ON ctx_case (case_id)",
    # One row per (company, purchasing document): the order's header values (section 7.3).
    "DROP TABLE IF EXISTS pg_temp.ctx_po",
    """
CREATE TEMP TABLE ctx_po ON COMMIT PRESERVE ROWS AS
WITH per_po AS (
    SELECT c.company, c.purchasing_document,
           min(c.vendor) AS vendor,
           min(c.document_type) AS doc_type,
           round(sum(c.net_value_eur), 2) AS grand_total_eur,
           bool_and(c.deleted) AS all_deleted
    FROM ctx_case AS c
    GROUP BY c.company, c.purchasing_document
), first_po AS (
    SELECT DISTINCT ON (c.company, c.purchasing_document)
           c.company, c.purchasing_document, c.po_create_at, c.po_create_user
    FROM ctx_case AS c
    ORDER BY c.company, c.purchasing_document, c.po_create_at, c.po_create_event
), first_pr AS (
    SELECT DISTINCT ON (c.company, c.purchasing_document)
           c.company, c.purchasing_document, c.pr_create_user
    FROM ctx_case AS c
    WHERE c.pr_create_at IS NOT NULL
    ORDER BY c.company, c.purchasing_document, c.pr_create_at, c.pr_create_event
)
SELECT p.company, p.purchasing_document,
       stg.ct_key('po', 'bpi', p.company || '.' || p.purchasing_document) AS po_key,
       p.doc_type, p.grand_total_eur,
       stg.ct_key('sup', 'bpi', p.vendor) AS sup_key,
       f.po_create_user AS created_by_user,
       (f.po_create_at AT TIME ZONE 'UTC')::date AS order_date,
       r.pr_create_user AS requested_by_user,
       p.all_deleted
FROM per_po AS p
JOIN first_po AS f USING (company, purchasing_document)
LEFT JOIN first_pr AS r USING (company, purchasing_document)
""",
    "CREATE INDEX ctx_po_key_idx ON ctx_po (po_key)",
    # The Record Invoice Receipt events, each with whether the next invoice event is a cancel (by
    # (occurred_at, event_id)). The lead() of the last event is NULL, so the flag is coalesced.
    "DROP TABLE IF EXISTS pg_temp.ctx_invoice",
    """
CREATE TEMP TABLE ctx_invoice ON COMMIT PRESERVE ROWS AS
SELECT s.event_id, s.case_id, s.occurred_at, s.cancelled
FROM (
    SELECT e.event_id, e.case_id, e.occurred_at, e.activity,
           coalesce(
               lead(e.activity) OVER (PARTITION BY e.case_id ORDER BY e.occurred_at, e.event_id)
                   = 'Cancel Invoice Receipt',
               false) AS cancelled
    FROM stg.bpi_event AS e
    WHERE e.activity IN ('Record Invoice Receipt', 'Cancel Invoice Receipt')
) AS s
WHERE s.activity = 'Record Invoice Receipt'
""",
    "CREATE INDEX ctx_invoice_case_idx ON ctx_invoice (case_id, occurred_at)",
    # One row per Clear Invoice event: the latest live invoice at or before it, else the earliest
    # live invoice after it. invoice_event_id is NULL when the case has no live invoice.
    "DROP TABLE IF EXISTS pg_temp.ctx_payment",
    """
CREATE TEMP TABLE ctx_payment ON COMMIT PRESERVE ROWS AS
SELECT e.event_id, e.case_id, coalesce(before_inv.invoice_event_id, after_inv.invoice_event_id) AS invoice_event_id
FROM stg.bpi_event AS e
LEFT JOIN LATERAL (
    SELECT i.event_id AS invoice_event_id
    FROM ctx_invoice AS i
    WHERE i.case_id = e.case_id AND NOT i.cancelled AND i.occurred_at <= e.occurred_at
    ORDER BY i.occurred_at DESC, i.event_id DESC
    LIMIT 1
) AS before_inv ON true
LEFT JOIN LATERAL (
    SELECT i.event_id AS invoice_event_id
    FROM ctx_invoice AS i
    WHERE i.case_id = e.case_id AND NOT i.cancelled AND i.occurred_at > e.occurred_at
    ORDER BY i.occurred_at, i.event_id
    LIMIT 1
) AS after_inv ON before_inv.invoice_event_id IS NULL
WHERE e.activity = 'Clear Invoice'
""",
    "CREATE INDEX ctx_payment_event_idx ON ctx_payment (event_id)",
    "ANALYZE ctx_case",
    "ANALYZE ctx_po",
    "ANALYZE ctx_invoice",
    "ANALYZE ctx_payment",
)

_SUPPLIER: Final[str] = """
WITH vendors AS (
    SELECT DISTINCT ON (c.vendor) c.vendor, c.vendor_name
    FROM stg.bpi_case AS c
    ORDER BY c.vendor, c.case_id
)
SELECT stg.ct_key('sup', 'bpi', v.vendor) AS id,
       'bpi' AS _src_system,
       v.vendor AS _src_record_id,
       'org.ct.main' AS org_id,
       v.vendor AS vendor_code,
       v.vendor_name AS name,
       false AS blocked_for_invoices,
       cur.contact_email AS contact_email,
       cur.risk_score AS risk_score,
       cur.legal_entity_id AS legal_entity_id,
       cur.rating AS rating,
       cur.payment_terms AS payment_terms
FROM vendors AS v
LEFT JOIN ont.supplier AS cur ON cur.id = stg.ct_key('sup', 'bpi', v.vendor)
ORDER BY id
"""

_EMPLOYEE: Final[str] = r"""
SELECT stg.ct_key('emp', 'bpi', u.user_code) AS id,
       'bpi' AS _src_system,
       u.user_code AS _src_record_id,
       'org.ct.main' AS org_id,
       u.user_code AS user_code,
       (u.user_code LIKE 'batch\_%') AS is_system_actor,
       cur.approval_limit_eur AS approval_limit_eur
FROM (SELECT DISTINCT e.user_code FROM stg.bpi_event AS e WHERE e.user_code IS NOT NULL) AS u
LEFT JOIN ont.employee AS cur ON cur.id = stg.ct_key('emp', 'bpi', u.user_code)
ORDER BY id
"""

_MATERIAL: Final[str] = """
WITH mats AS (
    SELECT DISTINCT c.mat_key, c.mat_text, c.spend_area_text, c.item_type
    FROM ctx_case AS c
    WHERE c.mat_key IS NOT NULL
)
SELECT m.mat_key AS id,
       'bpi' AS _src_system,
       m.mat_text AS _src_record_id,
       'org.ct.main' AS org_id,
       m.spend_area_text AS spend_area_text,
       m.item_type AS item_type
FROM mats AS m
ORDER BY id
"""

_PURCHASE_ORDER: Final[str] = """
SELECT p.po_key AS id,
       'bpi' AS _src_system,
       p.company || '.' || p.purchasing_document AS _src_record_id,
       'org.ct.main' AS org_id,
       p.purchasing_document AS document_no,
       p.company AS company,
       p.doc_type AS doc_type,
       CASE WHEN p.all_deleted THEN 'CANCELLED' ELSE 'APPROVED' END AS status,
       p.grand_total_eur AS grand_total_eur,
       CASE WHEN p.requested_by_user IS NULL THEN NULL
            ELSE stg.ct_key('emp', 'bpi', p.requested_by_user) END AS requested_by_id,
       cur.erp_name AS erp_name,
       p.sup_key AS supplier_id,
       CASE WHEN p.created_by_user IS NULL THEN NULL
            ELSE stg.ct_key('emp', 'bpi', p.created_by_user) END AS created_by_id,
       cur.approved_by_id AS approved_by_id,
       p.order_date AS order_date
FROM ctx_po AS p
LEFT JOIN ont.purchase_order AS cur ON cur.id = p.po_key
ORDER BY id
"""

_PO_ITEM_TEMPLATE: Final[str] = """
SELECT c.poi_key AS id,
       'bpi' AS _src_system,
       c.case_id AS _src_record_id,
       'org.ct.main' AS org_id,
       __FLOW_CASE__ AS flow_type,
       c.spend_area_text AS spend_area,
       c.net_value_eur AS net_value_eur,
       cur.quantity AS quantity,
       cur.unit_price_eur AS unit_price_eur,
       cur.promised_date AS promised_date,
       c.po_key AS purchase_order_id,
       c.mat_key AS material_id
FROM ctx_case AS c
LEFT JOIN ont.po_item AS cur ON cur.id = c.poi_key
ORDER BY id
"""
# The flow CASE is a constant built from FLOW_TYPE, never a runtime value.
_PO_ITEM: Final[str] = _PO_ITEM_TEMPLATE.replace("__FLOW_CASE__", _FLOW_CASE)

_PURCHASE_REQUISITION: Final[str] = """
SELECT stg.ct_key('pr', 'bpi', c.case_id) AS id,
       'bpi' AS _src_system,
       c.case_id AS _src_record_id,
       'org.ct.main' AS org_id,
       c.pr_create_at AS created_at,
       c.poi_key AS po_item_id,
       cur.total_amount_eur AS total_amount_eur,
       cur.priority AS priority,
       cur.department AS department,
       'CREATED' AS status,
       c.po_key AS purchase_order_id
FROM ctx_case AS c
LEFT JOIN ont.purchase_requisition AS cur ON cur.id = stg.ct_key('pr', 'bpi', c.case_id)
WHERE c.pr_create_at IS NOT NULL
ORDER BY id
"""

_GOODS_RECEIPT: Final[str] = """
SELECT stg.ct_key('gr', 'bpi', e.event_id) AS id,
       'bpi' AS _src_system,
       e.event_id AS _src_record_id,
       'org.ct.main' AS org_id,
       e.occurred_at AS posted_at,
       cur.quantity AS quantity,
       round(e.net_worth_eur, 2) AS value_eur,
       cur.erp_name AS erp_name,
       cur."condition" AS "condition",
       c.poi_key AS po_item_id
FROM stg.bpi_event AS e
JOIN ctx_case AS c ON c.case_id = e.case_id
LEFT JOIN ont.goods_receipt AS cur ON cur.id = stg.ct_key('gr', 'bpi', e.event_id)
WHERE e.activity = 'Record Goods Receipt'
ORDER BY id
"""

_INVOICE: Final[str] = """
WITH inv AS (
    SELECT e.event_id, e.occurred_at, round(e.net_worth_eur, 2) AS amount,
           c.poi_key, p.sup_key,
           CASE WHEN iv.cancelled THEN 'CANCELLED'
                WHEN paid.invoice_event_id IS NOT NULL THEN 'PAID'
                ELSE 'SUBMITTED' END AS status
    FROM stg.bpi_event AS e
    JOIN ctx_invoice AS iv ON iv.event_id = e.event_id
    JOIN ctx_case AS c ON c.case_id = e.case_id
    JOIN ctx_po AS p ON p.po_key = c.po_key
    LEFT JOIN (
        SELECT DISTINCT pay.invoice_event_id FROM ctx_payment AS pay WHERE pay.invoice_event_id IS NOT NULL
    ) AS paid ON paid.invoice_event_id = e.event_id
    WHERE e.activity = 'Record Invoice Receipt'
)
SELECT stg.ct_key('inv', 'bpi', i.event_id) AS id,
       'bpi' AS _src_system,
       i.event_id AS _src_record_id,
       'org.ct.main' AS org_id,
       cur.erp_name AS erp_name,
       cur.supplier_invoice_no AS supplier_invoice_no,
       i.amount AS amount_eur,
       CASE WHEN i.status = 'SUBMITTED' THEN i.amount ELSE 0 END AS outstanding_eur,
       i.status AS status,
       false AS is_return,
       coalesce(cur.on_hold, false) AS on_hold,
       cur.hold_comment AS hold_comment,
       i.occurred_at AS posted_at,
       cur.due_date AS due_date,
       i.poi_key AS po_item_id,
       i.sup_key AS supplier_id
FROM inv AS i
LEFT JOIN ont.invoice AS cur ON cur.id = stg.ct_key('inv', 'bpi', i.event_id)
ORDER BY id
"""

_PAYMENT: Final[str] = """
SELECT stg.ct_key('pay', 'bpi', e.event_id) AS id,
       'bpi' AS _src_system,
       e.event_id AS _src_record_id,
       'org.ct.main' AS org_id,
       e.occurred_at AS cleared_at,
       round(e.net_worth_eur, 2) AS amount_eur,
       cur.payment_method AS payment_method,
       stg.ct_key('inv', 'bpi', p.invoice_event_id) AS invoice_id
FROM ctx_payment AS p
JOIN stg.bpi_event AS e ON e.event_id = p.event_id
LEFT JOIN ont.payment AS cur ON cur.id = stg.ct_key('pay', 'bpi', e.event_id)
WHERE p.invoice_event_id IS NOT NULL
ORDER BY id
"""

_PROCESS_EVENT: Final[str] = """
SELECT stg.ct_key('evt', 'bpi', e.event_id) AS id,
       'bpi' AS _src_system,
       e.event_id AS _src_record_id,
       'org.ct.main' AS org_id,
       e.activity AS activity,
       e.occurred_at AS occurred_at,
       e.occurred_at AS recorded_at,
       e.ts_quality AS ts_quality,
       NULL::text AS cost_center,
       CASE WHEN e.user_code IS NULL THEN NULL
            ELSE stg.ct_key('emp', 'bpi', e.user_code) END AS performed_by_id
FROM stg.bpi_event AS e
ORDER BY id
"""

SELECT_SQL: Final[dict[str, str]] = {
    "supplier": _SUPPLIER,
    "employee": _EMPLOYEE,
    "material": _MATERIAL,
    "purchase_order": _PURCHASE_ORDER,
    "po_item": _PO_ITEM,
    "purchase_requisition": _PURCHASE_REQUISITION,
    "goods_receipt": _GOODS_RECEIPT,
    "invoice": _INVOICE,
    "payment": _PAYMENT,
    "process_event": _PROCESS_EVENT,
}
