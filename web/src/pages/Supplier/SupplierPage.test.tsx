import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import { jsonResponse, renderAt, signedInRoutes, stubApi } from "../../test/harness";
import type { SupplierDetail } from "../../api/types";

const SUPPLIER: SupplierDetail = {
  supplier: {
    id: "sup.bpi.1",
    vendor_code: "V0042",
    name: "Acme Coatings",
    blocked_for_invoices: false,
    rating: null,
    payment_terms: null,
    legal_entity_id: "le.1",
  },
  risk: {
    score: "72.00",
    band: "RED",
    contributions: { billing: "30.00", delivery: "42.00" },
    as_of: "2018-06-01",
  },
  trend: [
    { as_of: "2018-05-01", score: "60.00", band: "AMBER" },
    { as_of: "2018-06-01", score: "72.00", band: "RED" },
  ],
  legal_entity: {
    card: {
      id: "le.1",
      lei: "5493000SYNTHETIC01",
      legal_name: "Acme Coatings BV",
      status: "ACTIVE",
      jurisdiction: "NL",
      reporting_exceptions: null,
    },
    teaching_link: true,
    ancestors: [],
    children: [
      { id: "le.2", lei: "5493000SYNTHETIC02", legal_name: "Acme Coatings Sub", parent_id: "le.1", depth: 1, parent_link_teaching: true },
      { id: "le.3", lei: "5493000SYNTHETIC03", legal_name: "Acme Coatings Sub Sub", parent_id: "le.2", depth: 2 },
    ],
  },
  open_pos: [],
  open_invoices: [],
  exceptions: [],
  emails: [],
};

describe("SupplierPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows the risk factors, the trend and the legal entity with teaching-link badges", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/suppliers/sup.bpi.1": jsonResponse(SUPPLIER),
      }),
    );

    renderAt("/suppliers/sup.bpi.1");

    expect(await screen.findByRole("heading", { name: "Supplier Acme Coatings" })).toBeTruthy();
    const factors = screen.getByRole("table", { name: "Risk factor contributions" });
    expect(within(factors).getByRole("rowheader", { name: "billing" })).toBeTruthy();
    expect(screen.getByRole("table", { name: "Risk score by clock date" })).toBeTruthy();
    expect(screen.getAllByTestId("teaching-link-badge")).toHaveLength(2);
    expect(screen.getByText("Acme Coatings Sub Sub (LEI 5493000SYNTHETIC03, depth 2)")).toBeTruthy();
  });

  it("keeps the supplier query disabled and says why", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/suppliers/sup.bpi.1": jsonResponse(SUPPLIER),
      }),
    );

    renderAt("/suppliers/sup.bpi.1");

    const button = await screen.findByRole("button", { name: "Open supplier query" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/Supplier queries are fail-closed in Phase 5/)).toBeTruthy();
  });

  it("shows that no risk score exists yet when the API sends null", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/suppliers/sup.bpi.1": jsonResponse({ ...SUPPLIER, risk: null, trend: [] }),
      }),
    );

    renderAt("/suppliers/sup.bpi.1");

    expect(await screen.findByText("No risk score yet")).toBeTruthy();
    expect(screen.getByText("No factor contributions recorded.")).toBeTruthy();
  });
});
