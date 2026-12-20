import { configure, render } from "@testing-library/react";
import { vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { App } from "../App";
import type { Session } from "../api/types";

// Shared test helpers: a fetch stub that records every call, and a render of the whole app at a path.

// The whole app loads through a session call, then a page call. Under jsdom on a slow host that can
// pass the 1 s default of findBy*, so every async query gets 5 s.
configure({ asyncUtilTimeout: 5000 });

export interface Call {
  method: string;
  url: string;
  body: unknown;
  headers: Record<string, string>;
}

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export const SESSION: Session = {
  user_code: "mia.manager",
  roles: ["AP_MANAGER", "AP_CLERK"],
  limit_eur: "50000.00",
  clock_admin: true,
  csrf: "csrf-test-token",
};

type Handler = (call: Call) => Response;

// Routes are keyed "METHOD /path" (path without query). Unknown routes answer 404 so a test
// notices a request it did not expect.
export function stubApi(routes: Record<string, Handler | Response>): Call[] {
  const calls: Call[] = [];
  const fetchStub = vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, "http://workbench.test");
    const method = init?.method ?? "GET";
    const headers = Object.fromEntries(
      Object.entries((init?.headers ?? {}) as Record<string, string>),
    );
    const text = typeof init?.body === "string" ? init.body : undefined;
    const body: unknown = text === undefined ? undefined : (JSON.parse(text) as unknown);
    const call: Call = { method, url: `${url.pathname}${url.search}`, body, headers };
    calls.push(call);
    const route = routes[`${method} ${url.pathname}`];
    if (route === undefined) {
      return Promise.resolve(jsonResponse({ detail: `no stub for ${method} ${url.pathname}` }, 404));
    }
    const response = typeof route === "function" ? route(call) : route.clone();
    return Promise.resolve(response);
  });
  vi.stubGlobal("fetch", fetchStub);
  return calls;
}

export function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

export function signedInRoutes(extra: Record<string, Handler | Response> = {}): Record<string, Handler | Response> {
  return {
    "GET /api/session": jsonResponse(SESSION),
    ...extra,
  };
}
