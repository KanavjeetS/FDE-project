import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { jsonResponse, renderAt, signedInRoutes, stubApi } from "./test/harness";

describe("App shell", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends an anonymous visitor from a protected page to sign-in", async () => {
    stubApi({
      "GET /api/session": jsonResponse({ detail: "not signed in" }, 401),
      "GET /api/users": jsonResponse([{ user_code: "mia.manager", roles: ["AP_MANAGER"] }]),
    });

    renderAt("/inbox");

    expect(await screen.findByRole("heading", { name: "P2P Control Tower" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Exception inbox" })).toBeNull();
  });

  it("shows the signed-in layout with a skip link and primary navigation", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/inbox": jsonResponse({ as_of: "2018-06-01", total_groups: 0, groups: [], next_cursor: null }),
      }),
    );

    renderAt("/inbox");

    expect(await screen.findByRole("heading", { name: "Exception inbox" })).toBeTruthy();
    const skip = screen.getByRole("link", { name: "Skip to main content" });
    expect(skip.getAttribute("href")).toBe("#main");
    const nav = screen.getByRole("navigation", { name: "Primary" });
    expect(screen.getByRole("link", { name: "Inbox" }).closest("nav")).toBe(nav);
    expect(screen.getByRole("link", { name: "Admin" })).toBeTruthy();
    expect(screen.getByRole("main").id).toBe("main");
  });

  it("moves focus to main when the route changes", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/inbox": jsonResponse({ as_of: "2018-06-01", total_groups: 0, groups: [], next_cursor: null }),
        "GET /api/admin/clock": jsonResponse({ clock: { as_of: "2018-06-01", frozen: false, updated_at: "x" }, runs: [] }),
        "GET /api/admin/rules": jsonResponse([]),
        "GET /api/admin/audit": jsonResponse({ rows: [], next_cursor: null }),
      }),
    );

    renderAt("/inbox");
    await screen.findByRole("heading", { name: "Exception inbox" });
    fireEvent.click(screen.getByRole("link", { name: "Admin" }));

    await waitFor(() => {
      expect(document.activeElement?.id).toBe("main");
    });
  });
});
