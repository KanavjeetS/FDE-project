import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { jsonResponse, renderAt, SESSION, signedInRoutes, stubApi } from "../../test/harness";

const CLOCK = {
  clock: {
    as_of: "2018-06-01T00:00:00Z",
    mode: "STEPPING",
    step_seconds: 86400,
    updated_run_id: "run-7",
    updated_at: "2026-12-19T09:00:00Z",
  },
  runs: [
    {
      run_id: "run-7",
      as_of: "2018-06-01T00:00:00Z",
      engine: "zen",
      status: "FINISHED",
      started_at: "2026-12-19T08:59:00Z",
      finished_at: "2026-12-19T09:00:00Z",
      data_fingerprint: "abc",
      counts: { exceptions_open: 12 },
    },
  ],
};

const RULES = { rules: [{ rule_id: "R1", version: "R1-1+dd07cab6", last_run_id: "run-7" }] };

const AUDIT = {
  chain_ok: true,
  first_bad: null,
  rows: [
    {
      id: "au-1",
      action_key: "TRIAGE_ASSIGN",
      created_at: "2026-12-19T09:00:00Z",
      org_id: "org",
      hash: "0123456789abcdef",
      hash_prev: null,
      payload: { exception_id: "EX-1" },
    },
  ],
  next_cursor: "older-1",
};

function adminRoutes(extra: Record<string, Response> = {}) {
  return signedInRoutes({
    "GET /api/admin/clock": jsonResponse(CLOCK),
    "GET /api/admin/rules": jsonResponse(RULES),
    "GET /api/admin/audit": jsonResponse(AUDIT),
    ...extra,
  });
}

describe("AdminPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows the clock, the rule versions and the audit chain status", async () => {
    stubApi(adminRoutes());

    renderAt("/admin");

    expect(await screen.findByRole("heading", { name: "Admin" })).toBeTruthy();
    expect(await screen.findByText(/Clock at 2018-06-01T00:00:00Z/)).toBeTruthy();
    expect(screen.getByRole("table", { name: "Rule versions from the last logic runs" })).toBeTruthy();
    expect(screen.getByTestId("chain-status").textContent).toBe("Chain verified");
    expect(screen.getByRole("button", { name: "Load older records" })).toBeTruthy();
  });

  it("reports a broken chain with the first bad row", async () => {
    stubApi(adminRoutes({ "GET /api/admin/audit": jsonResponse({ ...AUDIT, chain_ok: false, first_bad: 3 }) }));

    renderAt("/admin");

    expect(await screen.findByTestId("chain-status")).toBeTruthy();
    expect(screen.getByTestId("chain-status").textContent).toBe("Chain check failed at row 3");
  });

  it("freezes the clock with a POST and the CSRF header", async () => {
    const calls = stubApi(
      adminRoutes({
        "POST /api/admin/clock": jsonResponse({
          status: "executed",
          action_id: "a-2",
          state: "EXECUTED",
          reason_code: "allowed",
          audit_id: "au-2",
        }),
      }),
    );

    renderAt("/admin");
    fireEvent.click(await screen.findByRole("button", { name: "Freeze clock" }));

    await waitFor(() => {
      expect(screen.getByText("Clock frozen (EXECUTED).")).toBeTruthy();
    });
    const post = calls.find((call) => call.method === "POST");
    expect(post?.body).toEqual({ op: "freeze" });
    expect(post?.headers["X-CT-CSRF"]).toBe(SESSION.csrf);
  });

  it("refuses an out-of-range advance without calling the server", async () => {
    const calls = stubApi(adminRoutes());

    renderAt("/admin");
    await screen.findByRole("button", { name: "Advance clock" });
    fireEvent.change(screen.getByLabelText("Days to advance"), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Advance clock" }));

    expect(await screen.findByText(/Enter a whole number of days from 1 to 3650/)).toBeTruthy();
    expect(calls.some((call) => call.method === "POST")).toBe(false);
  });

  it("disables clock changes for a person who is not a clock admin", async () => {
    stubApi(
      adminRoutes({
        "GET /api/session": jsonResponse({ ...SESSION, clock_admin: false }),
      }),
    );

    renderAt("/admin");

    await screen.findByText(/Only clock admins can change the clock/);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Freeze clock" }).disabled).toBe(true);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Advance clock" }).disabled).toBe(true);
  });

  it("explains that the admin reads need AP_MANAGER when the server answers 403", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/admin/clock": jsonResponse({ reason_code: "FORBIDDEN" }, 403),
        "GET /api/admin/rules": jsonResponse({ reason_code: "FORBIDDEN" }, 403),
        "GET /api/admin/audit": jsonResponse({ reason_code: "FORBIDDEN" }, 403),
      }),
    );

    renderAt("/admin");

    expect(await screen.findAllByText(/This needs the AP_MANAGER role\./)).toHaveLength(3);
  });
});
