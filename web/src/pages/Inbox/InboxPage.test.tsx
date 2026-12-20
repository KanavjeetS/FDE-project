import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { jsonResponse, renderAt, signedInRoutes, stubApi } from "../../test/harness";
import type { ExceptionDetail, ExceptionRow, InboxPage } from "../../api/types";

const INBOX: InboxPage = {
  as_of: "2018-06-01T00:00:00Z",
  total_groups: 2,
  groups: [
    {
      po_id: "PO-1",
      supplier: { id: "SUP-1", name: "Acme Coatings", risk_band: "RED" },
      n_open: 2,
      max_severity: "HIGH",
      value_at_risk_eur: "1200.00",
      rules: ["R1", "R3"],
      oldest_evidence_at: "2018-05-01T00:00:00Z",
      age_days: 31,
      owners: [],
    },
    {
      po_id: "PO-2",
      supplier: null,
      n_open: 1,
      max_severity: "LOW",
      value_at_risk_eur: "0.00",
      rules: ["DQ1"],
      oldest_evidence_at: "2018-05-20T00:00:00Z",
      age_days: 12,
      owners: ["ana.clerk"],
    },
  ],
  next_cursor: "cursor-2",
};

const EXCEPTION: ExceptionRow = {
  id: "EX-1",
  rule_id: "R1",
  severity: "HIGH",
  status: "OPEN",
  value_at_risk_eur: "1200.00",
  subject_type: "invoice",
  subject_key: "inv.bpi.1001",
  invoice_id: "inv.bpi.1001",
  owner: null,
  priority: "12.3400",
  recommended_action: "HoldInvoice",
  snoozed_until: null,
  dismiss_label: null,
};

const DETAIL: ExceptionDetail = {
  exception: {
    id: "EX-1",
    rule_id: "R1",
    rule_version: "R1-1+dd07cab6",
    status: "OPEN",
    severity: "HIGH",
    subject_key: "inv.bpi.1001",
    value_at_risk_eur: "1200.00",
    invoice_id: "inv.bpi.1001",
    po_item_id: null,
    purchase_order_id: "po.bpi.1",
    supplier_id: "sup.bpi.1",
    owner: null,
    snoozed_until: null,
    dismiss_label: null,
    note: null,
  },
  rule: { id: "R1", version: "R1-1+dd07cab6", reason: "Invoice over receipt." },
  features: {},
  feature_classes: {},
  evidence: {},
  relies_on_synthetic: false,
  timeline: [],
  recommended: { action: "HoldInvoice", target_type: "Invoice", target_key: "inv.bpi.1001", erp_name: null },
  actions: [],
};

function inboxRoutes(extra: Record<string, Response> = {}) {
  return signedInRoutes({
    "GET /api/inbox": jsonResponse(INBOX),
    "GET /api/inbox/PO-1/exceptions": jsonResponse([EXCEPTION]),
    "GET /api/exceptions/EX-1": jsonResponse(DETAIL),
    "POST /api/actions/precheck": jsonResponse({ ok: true, reason_code: "allowed", message: "Pre-check passed" }),
    ...extra,
  });
}

describe("InboxPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows one row per PO group with its supplier, risk band and severity as text", async () => {
    stubApi(inboxRoutes());
    renderAt("/inbox");

    const table = await screen.findByRole("table", { name: "Exception inbox" });
    const [firstRow] = within(table).getAllByTestId("inbox-group-row");
    if (firstRow === undefined) throw new Error("no group row");
    expect(within(firstRow).getByRole("button", { name: "Open PO PO-1" }).getAttribute("aria-expanded")).toBe("false");
    expect(within(firstRow).getByRole("link", { name: "Acme Coatings" })).toBeTruthy();
    expect(within(firstRow).getByText("Risk RED")).toBeTruthy();
    expect(within(firstRow).getByText("HIGH")).toBeTruthy();
  });

  it("says so when a PO group has no supplier", async () => {
    stubApi(inboxRoutes());
    renderAt("/inbox");

    expect(await screen.findByText("No supplier on this PO")).toBeTruthy();
  });

  it("expands a PO group to show its exceptions and opens the drawer from one", async () => {
    stubApi(inboxRoutes());
    renderAt("/inbox");

    fireEvent.click(await screen.findByRole("button", { name: "Open PO PO-1" }));
    const exceptionButton = await screen.findByRole("button", { name: "Open exception EX-1" });
    fireEvent.click(exceptionButton);

    expect(await screen.findByRole("dialog", { name: "Exception EX-1" })).toBeTruthy();
  });

  it("pages forward with the cursor in the query string", async () => {
    const calls = stubApi(inboxRoutes());
    renderAt("/inbox");

    fireEvent.click(await screen.findByRole("button", { name: "Next page" }));

    await waitFor(() => {
      expect(calls.some((call) => call.url === "/api/inbox?limit=50&cursor=cursor-2")).toBe(true);
    });
    expect(await screen.findByRole("button", { name: "First page" })).toBeTruthy();
  });

  it("sends the chosen rule as a filter", async () => {
    const calls = stubApi(inboxRoutes());
    renderAt("/inbox");
    await screen.findByRole("table", { name: "Exception inbox" });

    fireEvent.change(screen.getByLabelText("Rule"), { target: { value: "R3" } });

    await waitFor(() => {
      expect(calls.some((call) => call.url === "/api/inbox?limit=50&rule=R3")).toBe(true);
    });
  });
});
