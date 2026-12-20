// Response and request shapes for the workbench BFF. Source: webapi/API_CONTRACT.md.
// Money is a decimal string, times are ISO-8601 UTC strings. Extra fields may appear; the
// documented ones are not renamed.

export interface Session {
  user_code: string;
  roles: string[];
  limit_eur: string | null;
  clock_admin: boolean;
  csrf: string;
}

export interface UserOption {
  user_code: string;
  roles: string[];
}

export interface SupplierRef {
  id: string;
  name: string;
  risk_band: string | null;
}

export interface InboxGroup {
  po_id: string;
  supplier: SupplierRef | null;
  n_open: number;
  max_severity: string;
  value_at_risk_eur: string;
  rules: string[];
  oldest_evidence_at: string;
  age_days: number;
  owners: string[];
}

export interface InboxPage {
  as_of: string;
  total_groups: number;
  groups: InboxGroup[];
  next_cursor: string | null;
}

// One row under a PO group (GET /api/inbox/{po_id}/exceptions). RESOLVED rows are left out.
export interface ExceptionRow {
  id: string;
  rule_id: string;
  severity: string;
  status: string;
  value_at_risk_eur: string;
  subject_type: string;
  subject_key: string;
  invoice_id: string | null;
  owner: string | null;
  priority: string;
  recommended_action: string | null;
  snoozed_until: string | null;
  dismiss_label: string | null;
}

// The exception block of GET /api/exceptions/{id}. It has fewer fields than a row.
export interface ExceptionDetailHeader {
  id: string;
  rule_id: string;
  rule_version: string;
  status: string;
  severity: string;
  subject_key: string;
  value_at_risk_eur: string;
  invoice_id: string | null;
  po_item_id: string | null;
  purchase_order_id: string | null;
  supplier_id: string | null;
  owner: string | null;
  snoozed_until: string | null;
  dismiss_label: string | null;
  note: string | null;
}

export interface TimelineEntry {
  at: string;
  kind: string;
  label: string;
  source: string;
}

export interface ExceptionAction {
  id: string;
  type: string;
  state: string;
  requester: string;
  at: string;
}

export interface Recommended {
  action: string | null;
  target_type: string | null;
  target_key: string | null;
  erp_name: string | null;
}

export interface ExceptionDetail {
  exception: ExceptionDetailHeader;
  rule: { id: string; version: string; reason: string };
  features: Record<string, unknown>;
  feature_classes: Record<string, unknown>;
  evidence: Record<string, unknown>;
  relies_on_synthetic: boolean;
  timeline: TimelineEntry[];
  recommended: Recommended;
  actions: ExceptionAction[];
}

export interface PrecheckResult {
  ok: boolean;
  reason_code: string;
  message: string;
}

// POST /api/actions answers 202 accepted (or 409 refused, which the client turns into an error).
export interface ActionAccepted {
  of_action_id: string;
  status: string;
  reason_code: string | null;
}

// GET /api/actions/{of_action_id}
export type ActionStateName = "REQUESTED" | "ACCEPTED" | "EXECUTED" | "FAILED" | "UNDONE";

export interface ActionState {
  of_action_id: string;
  action_id: string | null;
  state: ActionStateName;
  reason: string | null;
}

export interface ActionRequest {
  action_type: string;
  target_key: string;
  exception_id?: string | undefined;
  params: Record<string, unknown>;
}

// POST /api/triage and POST /api/admin/clock answer with the action-service result.
export interface ActionResult {
  status: string;
  action_id: string;
  state: string;
  reason_code: string;
  audit_id: string;
}

export type TriageOp = "assign" | "snooze" | "dismiss";

export interface TriageRequest {
  exception_id: string;
  op: TriageOp;
  label?: string | undefined;
  until?: string | undefined;
  note?: string | undefined;
}

export type ClockOp = "freeze" | "advance";

export interface ClockRequest {
  op: ClockOp;
  value?: number | undefined;
}

export interface SupplierDetail {
  supplier: {
    id: string;
    vendor_code: string;
    name: string;
    blocked_for_invoices: boolean;
    rating: string | null;
    payment_terms: string | null;
    legal_entity_id: string | null;
  };
  risk: {
    score: string;
    band: string;
    contributions: Record<string, unknown>;
    as_of: string;
  } | null;
  trend: { as_of: string; score: string; band: string }[];
  legal_entity: LegalEntityView;
  open_pos: Record<string, unknown>[];
  open_invoices: Record<string, unknown>[];
  exceptions: Record<string, unknown>[];
  emails: Record<string, unknown>[];
}

export interface LegalEntityCard {
  id: string;
  lei: string;
  legal_name: string;
  status: string | null;
  jurisdiction: string | null;
  reporting_exceptions: unknown;
}

export interface LegalEntityNode {
  id: string;
  lei: string;
  legal_name: string;
  depth: number;
  parent_id?: string | null | undefined;
  parent_link_teaching?: boolean | undefined;
}

export interface LegalEntityView {
  card: LegalEntityCard | null;
  teaching_link: boolean;
  ancestors: LegalEntityNode[];
  children: LegalEntityNode[];
}

export interface PurchaseOrderDetail {
  po: {
    id: string;
    document_no: string | null;
    company: string | null;
    status: string;
    grand_total_eur: string;
    order_date: string | null;
    supplier_id: string | null;
    erp_name: string | null;
  };
  items: Record<string, unknown>[];
  match: MatchRow[];
  process: {
    flow_type: string | null;
    events: { at: string; activity: string; item_id: string; in_reference: boolean }[];
    reference: string[];
    deviations: { item_id: string; check_id: string; evidence: Record<string, unknown> }[];
  };
  erp_links: { type: string; name: string; url: string | null }[];
}

export interface MatchRow {
  item_id: string;
  material: string;
  po_qty: string | null;
  po_value: string | null;
  gr_qty: string | null;
  gr_value: string | null;
  inv_qty: string | null;
  inv_value: string | null;
  status: string;
}

export interface AdminClock {
  as_of: string;
  // FROZEN or STEPPING, per API_CONTRACT.md.
  mode: string;
  step_seconds: number | null;
  updated_run_id: string | null;
  updated_at: string;
}

export interface AdminRun {
  run_id: string;
  as_of: string;
  engine: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  data_fingerprint: string | null;
  counts: Record<string, unknown>;
}

export interface AdminClockView {
  clock: AdminClock;
  runs: AdminRun[];
}

export interface AdminRuleVersion {
  rule_id: string;
  version: string;
  last_run_id: string | null;
}

export interface AuditRow {
  id: string;
  action_key: string;
  created_at: string;
  org_id: string;
  hash: string;
  hash_prev: string | null;
  payload: Record<string, unknown>;
}

export interface AuditPage {
  chain_ok: boolean;
  first_bad: number | null;
  rows: AuditRow[];
  next_cursor: string | null;
}
