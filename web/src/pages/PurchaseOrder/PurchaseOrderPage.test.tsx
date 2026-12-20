import { afterEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import { jsonResponse, renderAt, signedInRoutes, stubApi } from "../../test/harness";
import type { PurchaseOrderDetail } from "../../api/types";

const PO: PurchaseOrderDetail = {
  po: {
    id: "po.bpi.1",
    document_no: "4500000001",
    company: "companyID_0000",
    status: "OPEN",
    grand_total_eur: "5000.00",
    order_date: "2018-05-01",
    supplier_id: "sup.bpi.1",
    erp_name: "PUR-ORD-1",
  },
  items: [{ id: "poi.bpi.10", material_id: "mat.1", quantity: "5", net_value_eur: "500.00" }],
  match: [
    {
      item_id: "10",
      material: "MAT-7",
      po_qty: "5",
      po_value: "500.00",
      gr_qty: "4",
      gr_value: "400.00",
      inv_qty: null,
      inv_value: "500.00",
      status: "INVOICE_VALUE_DIFFERS",
    },
  ],
  process: {
    flow_type: "THREE_WAY",
    events: [
      { at: "2018-05-02T00:00:00Z", activity: "Record Invoice Receipt", item_id: "10", in_reference: true },
      { at: "2018-05-03T00:00:00Z", activity: "Remove Payment Block", item_id: "10", in_reference: false },
    ],
    reference: ["Create Purchase Order Item", "Record Goods Receipt", "Clear Invoice"],
    deviations: [{ item_id: "10", check_id: "D2", evidence: { reason: "invoice cleared before receipt" } }],
  },
  erp_links: [
    { type: "Purchase Order", name: "PUR-ORD-1", url: "http://erp.localhost/app/purchase-order/PUR-ORD-1" },
    { type: "Purchase Invoice", name: "ACC-PINV-9", url: null },
  ],
};

describe("PurchaseOrderPage", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows the match grid, the process path and the deviations in words", async () => {
    stubApi(
      signedInRoutes({
        "GET /api/purchase-orders/po.bpi.1": jsonResponse(PO),
      }),
    );

    renderAt("/purchase-orders/po.bpi.1");

    expect(await screen.findByRole("heading", { name: "Purchase order po.bpi.1" })).toBeTruthy();
    const grid = screen.getByRole("table", { name: /Three-way match/ });
    expect(within(grid).getByRole("rowheader", { name: "10" })).toBeTruthy();
    expect(within(grid).getByText("Invoice value differs")).toBeTruthy();
    expect(within(grid).getByText("not in ontology")).toBeTruthy();
    expect(screen.getByText(/Item 10, check D2: reason: invoice cleared before receipt/)).toBeTruthy();
    expect(screen.getByText(/not in the reference flow/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Purchase Order PUR-ORD-1 in ERPNext" })).toBeTruthy();
    expect(screen.getByText(/ERPNext link not configured/)).toBeTruthy();
  });

  it("disables approve and raise with the fail-closed reason, and never calls the pre-check", async () => {
    const calls = stubApi(
      signedInRoutes({
        "GET /api/purchase-orders/po.bpi.1": jsonResponse(PO),
      }),
    );

    renderAt("/purchase-orders/po.bpi.1");

    const approve = await screen.findByRole("button", { name: "Approve PO" });
    expect((approve as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("button", { name: "Raise follow-up PO" })).toBeTruthy();
    expect(screen.getAllByText(/fail-closed in Phase 5/)).toHaveLength(2);
    expect(calls.some((call) => call.url === "/api/actions/precheck")).toBe(false);
  });
});
