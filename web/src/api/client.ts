import type {
  ActionAccepted,
  ActionRequest,
  ActionResult,
  ActionState,
  AdminClockView,
  AdminRuleVersion,
  AuditPage,
  ClockRequest,
  ExceptionDetail,
  ExceptionRow,
  InboxPage,
  PrecheckResult,
  PurchaseOrderDetail,
  Session,
  SupplierDetail,
  TriageRequest,
  UserOption,
} from "./types";

// The browser never holds the bearer or the ERPNext key. The only browser secret is the CSRF
// token from the session response, kept in memory and sent as X-CT-CSRF on every mutating call.
let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

export class ApiError extends Error {
  readonly status: number;
  readonly reasonCode: string | undefined;

  constructor(status: number, message: string, reasonCode?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.reasonCode = reasonCode;
  }
}

type Method = "GET" | "POST" | "DELETE";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// Error bodies are {"reason_code": "<CODE>"} (plus "field" for validation). Some carry a detail string.
function describeError(status: number, data: unknown): { message: string; reasonCode?: string } {
  if (isRecord(data)) {
    const reason = typeof data.reason_code === "string" ? data.reason_code : undefined;
    const detail = typeof data.detail === "string" ? data.detail : undefined;
    if (reason !== undefined) {
      return { message: detail ?? `Refused: ${reason}`, reasonCode: reason };
    }
    if (detail !== undefined) {
      return { message: detail };
    }
  }
  return { message: `Request failed with HTTP ${String(status)}` };
}

async function request<T>(method: Method, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const init: RequestInit = { method, headers, credentials: "same-origin" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (method !== "GET" && csrfToken !== null) {
    headers["X-CT-CSRF"] = csrfToken;
  }

  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(0, "The workbench API is unreachable. Check that webapi is running.");
  }

  const text = await response.text();
  let data: unknown = undefined;
  if (text.length > 0) {
    try {
      data = JSON.parse(text) as unknown;
    } catch {
      data = undefined;
    }
  }

  if (!response.ok) {
    const { message, reasonCode } = describeError(response.status, data);
    throw new ApiError(response.status, message, reasonCode);
  }
  return data as T;
}

// Turns any thrown value into text a person can read. Refusals keep their reason code.
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return error.reasonCode !== undefined ? `${error.message} (${error.reasonCode})` : error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "Something went wrong";
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const text = search.toString();
  return text.length > 0 ? `?${text}` : "";
}

const enc = encodeURIComponent;

export interface InboxQuery {
  limit?: number | undefined;
  cursor?: string | undefined;
  rule?: string | undefined;
  severity?: string | undefined;
}

export const api = {
  users: () => request<UserOption[]>("GET", "/api/users"),

  async session(): Promise<Session> {
    const session = await request<Session>("GET", "/api/session");
    setCsrfToken(session.csrf);
    return session;
  },

  async createSession(userCode: string): Promise<Session> {
    const session = await request<Session>("POST", "/api/session", { user_code: userCode });
    setCsrfToken(session.csrf);
    return session;
  },

  async deleteSession(): Promise<void> {
    await request<unknown>("DELETE", "/api/session");
    setCsrfToken(null);
  },

  inbox: (params: InboxQuery) =>
    request<InboxPage>("GET", `/api/inbox${query({ limit: 50, ...params })}`),

  inboxExceptions: (poId: string) =>
    request<ExceptionRow[]>("GET", `/api/inbox/${enc(poId)}/exceptions`),

  exception: (id: string) => request<ExceptionDetail>("GET", `/api/exceptions/${enc(id)}`),

  supplier: (id: string) => request<SupplierDetail>("GET", `/api/suppliers/${enc(id)}`),

  purchaseOrder: (id: string) =>
    request<PurchaseOrderDetail>("GET", `/api/purchase-orders/${enc(id)}`),

  adminClock: () => request<AdminClockView>("GET", "/api/admin/clock"),

  async adminRules(): Promise<AdminRuleVersion[]> {
    const body = await request<{ rules: AdminRuleVersion[] }>("GET", "/api/admin/rules");
    // Tolerate a missing or malformed list rather than letting the page crash on .map.
    return Array.isArray(body.rules) ? body.rules : [];
  },

  adminAudit: (cursor?: string) =>
    request<AuditPage>("GET", `/api/admin/audit${query({ cursor, limit: 50 })}`),

  precheck: (body: ActionRequest) =>
    request<PrecheckResult>("POST", "/api/actions/precheck", body),

  submitAction: (body: ActionRequest) => request<ActionAccepted>("POST", "/api/actions", body),

  actionState: (ofActionId: string) =>
    request<ActionState>("GET", `/api/actions/${enc(ofActionId)}`),

  triage: (body: TriageRequest) => request<ActionResult>("POST", "/api/triage", body),

  clock: (body: ClockRequest) => request<ActionResult>("POST", "/api/admin/clock", body),
};
