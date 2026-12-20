import { afterEach, describe, expect, it, vi } from "vitest";
import { jsonResponse, SESSION, stubApi } from "../test/harness";
import { ApiError, api, errorMessage, setCsrfToken } from "./client";

describe("api client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it("sends the CSRF token only on mutating calls", async () => {
    const calls = stubApi({
      "GET /api/session": jsonResponse(SESSION),
      "POST /api/triage": jsonResponse({ status: "accepted", of_action_id: "wb-1" }, 202),
    });

    await api.session();
    await api.triage({ exception_id: "EX-1", op: "assign" });

    const get = calls.find((call) => call.method === "GET");
    const post = calls.find((call) => call.method === "POST");
    expect(get?.headers["X-CT-CSRF"]).toBeUndefined();
    expect(post?.headers["X-CT-CSRF"]).toBe(SESSION.csrf);
    expect(post?.body).toEqual({ exception_id: "EX-1", op: "assign" });
  });

  it("keeps a refusal reason code on the thrown error", async () => {
    stubApi({
      "POST /api/triage": jsonResponse({ status: "refused", reason_code: "EXCEPTION_CLOSED" }, 409),
    });
    setCsrfToken("t");

    const failure: unknown = await api.triage({ exception_id: "EX-9", op: "assign" }).catch((error: unknown) => error);

    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).status).toBe(409);
    expect((failure as ApiError).reasonCode).toBe("EXCEPTION_CLOSED");
    expect(errorMessage(failure)).toContain("EXCEPTION_CLOSED");
  });

  it("reports an unreachable API as a status 0 error", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));

    const failure: unknown = await api.users().catch((error: unknown) => error);

    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).status).toBe(0);
    expect(errorMessage(failure)).toMatch(/unreachable/);
  });

  it("builds the inbox query without empty filters", async () => {
    const calls = stubApi({
      "GET /api/inbox": jsonResponse({ as_of: "2018-06-01", total_groups: 0, groups: [], next_cursor: null }),
    });

    await api.inbox({ limit: 50, cursor: "abc", rule: undefined, severity: "" });

    expect(calls[0]?.url).toBe("/api/inbox?limit=50&cursor=abc");
  });

  it("encodes identifiers in paths", async () => {
    const calls = stubApi({
      "GET /api/suppliers/SUP%2F1": jsonResponse({ supplier: { id: "SUP/1", name: "x", risk_band: null } }),
    });

    await api.supplier("SUP/1").catch(() => undefined);

    expect(calls[0]?.url).toBe("/api/suppliers/SUP%2F1");
  });
});
