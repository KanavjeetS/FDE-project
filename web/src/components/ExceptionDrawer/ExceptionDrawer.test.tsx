import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { ExceptionDrawer } from "./ExceptionDrawer";
import { SessionProvider } from "../../session/SessionContext";
import { jsonResponse, SESSION, stubApi } from "../../test/harness";
import { setCsrfToken } from "../../api/client";
import type { ExceptionDetail, Session } from "../../api/types";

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
  rule: { id: "R1", version: "2", reason: "Invoice is 7 percent over the receipt value." },
  features: { gap_eur: 84 },
  feature_classes: { gap_eur: "derived" },
  evidence: { po: "PO-1" },
  relies_on_synthetic: false,
  timeline: [{ at: "2018-06-01T00:00:00Z", kind: "event", label: "Record Invoice Receipt", source: "bpi" }],
  recommended: {
    action: "HoldInvoice",
    target_type: "invoice",
    target_key: "inv.bpi.1001",
    erp_name: "ACC-PINV-1",
  },
  actions: [],
};

function routes(session: Session, extra: Record<string, Response> = {}) {
  return {
    "GET /api/session": jsonResponse(session),
    "GET /api/exceptions/EX-1": jsonResponse(DETAIL),
    "POST /api/actions/precheck": jsonResponse({ ok: true, reason_code: "OK", message: "" }),
    ...extra,
  };
}

// The drawer is opened from a button, the way the inbox opens it, so focus return can be checked.
function Opener() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => { setOpen(true); }}>
        Open exception EX-1
      </button>
      {open && (
        <ExceptionDrawer
          exceptionId="EX-1"
          onClose={() => {
            setOpen(false);
          }}
        />
      )}
    </>
  );
}

function renderDrawer() {
  return render(
    <SessionProvider>
      <Opener />
    </SessionProvider>,
  );
}

describe("ExceptionDrawer", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it("is a modal dialog named for the exception and takes focus on open", async () => {
    stubApi(routes(SESSION));
    renderDrawer();

    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));

    const dialog = await screen.findByRole("dialog", { name: "Exception EX-1" });
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(document.activeElement).toBe(dialog);
  });

  it("keeps the dialog's name once the exception has loaded", async () => {
    stubApi(routes(SESSION));
    renderDrawer();

    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));
    // The loaded body (triage buttons) is present, so this is the loaded dialog, not the loading one.
    await screen.findByRole("button", { name: "Assign to me" });

    expect(screen.getByRole("dialog", { name: "Exception EX-1" })).toBeTruthy();
  });

  it("closes on Escape and returns focus to the element that opened it", async () => {
    stubApi(routes(SESSION));
    renderDrawer();
    const opener = screen.getByRole("button", { name: "Open exception EX-1" });
    // A keyboard user focuses the row first, then presses Enter. jsdom's click does not move focus.
    opener.focus();
    fireEvent.click(opener);
    await screen.findByRole("dialog", { name: "Exception EX-1" });

    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(document.activeElement).toBe(opener);
  });

  it("keeps Tab and Shift+Tab inside the dialog", async () => {
    stubApi(routes(SESSION));
    renderDrawer();
    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));
    const dialog = await screen.findByRole("dialog", { name: "Exception EX-1" });
    await screen.findByRole("heading", { name: "Triage" });

    const focusables = Array.from(
      dialog.querySelectorAll<HTMLElement>("button:not([disabled]), input:not([disabled]), select:not([disabled])"),
    );
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (first === undefined || last === undefined) throw new Error("dialog has no focusable controls");

    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(document.activeElement).toBe(first);

    fireEvent.keyDown(first, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);
  });

  it("keeps the hold action disabled until a reason is typed, then re-runs the pre-check", async () => {
    const calls = stubApi(routes(SESSION));
    renderDrawer();
    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));
    await screen.findByRole("dialog", { name: "Exception EX-1" });

    const hold = await screen.findByRole("button", { name: "Hold invoice" });
    expect((hold as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByRole("textbox", { name: "Hold reason" }), {
      target: { value: "Price differs from PO" },
    });

    await waitFor(() => {
      expect(screen.getByRole<HTMLButtonElement>("button", { name: "Hold invoice" }).disabled).toBe(false);
    });
    const precheck = calls.filter((call) => call.url === "/api/actions/precheck").at(-1);
    expect(precheck?.body).toMatchObject({
      action_type: "HoldInvoice",
      target_key: "inv.bpi.1001",
      exception_id: "EX-1",
      params: { reason: "Price differs from PO" },
    });
  });

  it("assigns the exception to the signed-in person with the CSRF header", async () => {
    setCsrfToken(SESSION.csrf);
    const calls = stubApi(
      routes(SESSION, {
        "POST /api/triage": jsonResponse({
          status: "executed",
          action_id: "a-1",
          state: "EXECUTED",
          reason_code: "allowed",
          audit_id: "au-1",
        }),
      }),
    );
    renderDrawer();
    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));
    const assign = await screen.findByRole("button", { name: "Assign to me" });
    await waitFor(() => {
      expect((assign as HTMLButtonElement).disabled).toBe(false);
    });

    fireEvent.click(assign);

    expect(await screen.findByText("Action EXECUTED")).toBeTruthy();
    const triage = calls.find((call) => call.url === "/api/triage");
    expect(triage?.body).toEqual({ exception_id: "EX-1", op: "assign" });
    expect(triage?.headers["X-CT-CSRF"]).toBe(SESSION.csrf);
  });

  it("disables triage with a reason for a role that cannot triage", async () => {
    stubApi(routes({ ...SESSION, roles: ["AUDITOR"] }));
    renderDrawer();
    fireEvent.click(screen.getByRole("button", { name: "Open exception EX-1" }));
    await screen.findByRole("dialog", { name: "Exception EX-1" });

    await waitFor(() => {
      expect(screen.getByText("Your role cannot triage exceptions.")).toBeTruthy();
    });
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Assign to me" }).disabled).toBe(true);
  });
});
