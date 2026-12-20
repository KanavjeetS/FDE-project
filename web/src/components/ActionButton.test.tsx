import { afterEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ActionButton } from "./ActionButton";
import { jsonResponse, stubApi } from "../test/harness";
import { setCsrfToken } from "../api/client";

const baseProps = {
  actionType: "HoldInvoice",
  targetKey: "inv.bpi.1001",
  exceptionId: "EX-1",
  params: { reason: "Price differs from PO", exception_id: "EX-1" },
  label: "Hold invoice",
  confirmText: "Holds the invoice in ERPNext.",
};

describe("ActionButton", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it("shows the pre-check as passed and enables the button", async () => {
    stubApi({ "POST /api/actions/precheck": jsonResponse({ ok: true, reason_code: "OK", message: "" }) });

    render(<ActionButton {...baseProps} />);

    expect(await screen.findByText("Pre-check passed")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Hold invoice" });
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows the refusal reason and keeps the button disabled", async () => {
    stubApi({
      "POST /api/actions/precheck": jsonResponse({
        ok: false,
        reason_code: "ALREADY_HELD",
        message: "The invoice is already on hold",
      }),
    });

    render(<ActionButton {...baseProps} label="Release invoice" actionType="ReleaseInvoice" />);

    expect(await screen.findByText("Pre-check refused: The invoice is already on hold")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Release invoice" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.getAttribute("aria-describedby")).toContain("precheck");
  });

  it("does not call the server for a fail-closed action and says why", () => {
    const calls = stubApi({});

    render(
      <ActionButton
        {...baseProps}
        actionType="ApprovePurchaseOrder"
        targetKey="PO-1"
        exceptionId={undefined}
        params={{ comment: null }}
        label="Approve PO"
        unavailableReason="Fail-closed in Phase 5."
      />,
    );

    expect(screen.getByText("Pre-check refused: Fail-closed in Phase 5.")).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Approve PO" }).disabled).toBe(true);
    expect(calls).toHaveLength(0);
  });

  it("submits, polls the state to EXECUTED and reports it", async () => {
    setCsrfToken("csrf-x");
    const calls = stubApi({
      "POST /api/actions/precheck": jsonResponse({ ok: true, reason_code: "OK", message: "" }),
      "POST /api/actions": jsonResponse({ status: "accepted", of_action_id: "wb-abc" }, 202),
      "GET /api/actions/wb-abc": jsonResponse({ of_action_id: "wb-abc", action_id: "a1", state: "EXECUTED" }),
    });
    const onDone = vi.fn();

    render(<ActionButton {...baseProps} onDone={onDone} />);
    await screen.findByText("Pre-check passed");
    fireEvent.click(screen.getByRole("button", { name: "Hold invoice" }));

    expect(await screen.findByText("Action EXECUTED", undefined, { timeout: 4000 })).toBeTruthy();
    expect(onDone).toHaveBeenCalledWith("EXECUTED");
    const submit = calls.find((call) => call.method === "POST" && call.url === "/api/actions");
    expect(submit?.body).toEqual({
      action_type: "HoldInvoice",
      target_key: "inv.bpi.1001",
      exception_id: "EX-1",
      params: { reason: "Price differs from PO", exception_id: "EX-1" },
    });
    expect(submit?.headers["X-CT-CSRF"]).toBe("csrf-x");
  });

  it("reports a business refusal at submit with its reason code", async () => {
    stubApi({
      "POST /api/actions/precheck": jsonResponse({ ok: true, reason_code: "OK", message: "" }),
      "POST /api/actions": jsonResponse({ status: "refused", reason_code: "PERMISSION_DENIED" }, 409),
    });

    render(<ActionButton {...baseProps} />);
    await screen.findByText("Pre-check passed");
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: "Hold invoice" }));
    });

    await waitFor(() => {
      expect(screen.getByText(/Action REFUSED: PERMISSION_DENIED/)).toBeTruthy();
    });
  });
});
