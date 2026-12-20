import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { jsonResponse, renderAt, SESSION, stubApi } from "../../test/harness";

describe("LoginPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("lists the enabled people and signs in as the chosen one", async () => {
    const calls = stubApi({
      "GET /api/session": jsonResponse({ detail: "no session" }, 401),
      "GET /api/users": jsonResponse([
        { user_code: "mia.manager", roles: ["AP_MANAGER"] },
        { user_code: "sam.clerk", roles: ["AP_CLERK"] },
      ]),
      "POST /api/session": jsonResponse(SESSION),
      "GET /api/inbox": jsonResponse({ as_of: "2018-06-01", total_groups: 0, groups: [], next_cursor: null }),
    });

    renderAt("/login");

    const select = await screen.findByLabelText("Person");
    expect(screen.getByRole("option", { name: "mia.manager (AP_MANAGER)" })).toBeTruthy();
    const signIn = screen.getByRole("button", { name: "Sign in" });
    expect((signIn as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(select, { target: { value: "mia.manager" } });
    expect((signIn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(signIn);

    expect(await screen.findByRole("heading", { name: "Exception inbox" })).toBeTruthy();
    const post = calls.find((call) => call.method === "POST" && call.url === "/api/session");
    expect(post?.body).toEqual({ user_code: "mia.manager" });
    await waitFor(() => {
      expect(calls.some((call) => call.url.startsWith("/api/inbox"))).toBe(true);
    });
  });

  it("shows an alert when the list of people cannot be loaded", async () => {
    stubApi({
      "GET /api/session": jsonResponse({ detail: "no session" }, 401),
      "GET /api/users": jsonResponse({ detail: "webapi is down" }, 503),
    });

    renderAt("/login");

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("webapi is down")).toBeTruthy();
  });
});
