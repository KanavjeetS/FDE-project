// G6.1 (PHASE_6_PLAN section 2): mia.manager signs in, opens the inbox, opens the exception picked by
// the target picker, assigns it to herself, holds its invoice with a reason, and releases it with an
// override reason. Each action must reach EXECUTED; a screenshot is taken and attached at each step.
// The record the after-check (G6.2) reads is written to data/work/gate6/e2e.json, even on failure.
import { expect, test } from "@playwright/test";
import type { APIRequestContext } from "@playwright/test";
import { openInboxAtTarget, readTarget, shot, signIn, writeJson } from "./gate6-helpers";
import type { Target } from "./gate6-helpers";

interface E2eRecord {
  manager: string;
  exception_id: string;
  po_id: string;
  invoice_key: string;
  erp_name: string;
  hold_reason: string;
  override_reason: string;
  triage_action_id: string | null;
  hold_of_action_id: string | null;
  release_of_action_id: string | null;
  cleanup_release_of_action_id: string | null;
  steps: string[];
  finished: boolean;
}

const MANAGER = "mia.manager";

// If the hold went through and the release did not, put the invoice back (as the manager, through the
// action service), so a failed run never leaves learner1 held.
async function releaseThroughApi(request: APIRequestContext, target: Target, reason: string): Promise<string | null> {
  const session = (await (await request.get("/api/session")).json()) as { csrf: string };
  const response = await request.post("/api/actions", {
    headers: { "X-CT-CSRF": session.csrf },
    data: {
      action_type: "ReleaseInvoice",
      target_key: target.invoice_key,
      exception_id: target.exception_id,
      params: { override_reason: reason, exceptions_resolved: false },
    },
  });
  if (!response.ok()) {
    return null;
  }
  return ((await response.json()) as { of_action_id: string }).of_action_id;
}

function isActionPost(url: string, method: string): boolean {
  return new URL(url).pathname === "/api/actions" && method === "POST";
}

test.describe("G6.1 triage, hold and release on learner1", () => {
  test("mia.manager triages, holds and releases an invoice through the UI", async ({ page }, testInfo) => {
    test.setTimeout(300_000);
    const target = readTarget();
    const stamp = new Date().toISOString().slice(0, 19).replace(/[-:T]/g, "");
    const record: E2eRecord = {
      manager: MANAGER,
      exception_id: target.exception_id,
      po_id: target.po_id,
      invoice_key: target.invoice_key,
      erp_name: target.erp_name,
      hold_reason: `Gate 6 hold ${stamp}`,
      override_reason: `Gate 6 release ${stamp}`,
      triage_action_id: null,
      hold_of_action_id: null,
      release_of_action_id: null,
      cleanup_release_of_action_id: null,
      steps: [],
      finished: false,
    };
    let held = false;
    let released = false;

    try {
      await page.goto("/login");
      await shot(page, testInfo, "g61-01-login");
      await signIn(page, MANAGER);
      record.steps.push("signed in");
      await shot(page, testInfo, "g61-02-inbox");

      await openInboxAtTarget(page, target);
      await page.getByRole("button", { name: `Open PO ${target.po_id}`, exact: true }).click();
      const opener = page.getByRole("button", { name: `Open exception ${target.exception_id}`, exact: true });
      await expect(opener).toBeVisible();
      record.steps.push("group opened");
      await shot(page, testInfo, "g61-03-group-open");

      await opener.click();
      const drawer = page.getByRole("dialog", { name: `Exception ${target.exception_id}`, exact: true });
      await expect(drawer).toBeVisible();
      record.steps.push("drawer opened");
      await shot(page, testInfo, "g61-04-drawer");

      // Triage: assign to me. The triage is written and EXECUTED at once.
      const triageReply = page.waitForResponse(
        (response) => new URL(response.url()).pathname === "/api/triage" && response.request().method() === "POST",
      );
      await drawer.getByRole("button", { name: "Assign to me", exact: true }).click();
      const triage = (await (await triageReply).json()) as { state: string; action_id: string };
      expect(triage.state).toBe("EXECUTED");
      record.triage_action_id = triage.action_id;
      await expect(drawer.getByTestId("triage-status")).toHaveText("Action EXECUTED");
      record.steps.push("assigned to me");
      await shot(page, testInfo, "g61-05-assigned");

      // Hold: the pre-check must pass before the button can be clicked.
      await drawer.getByRole("textbox", { name: "Hold reason", exact: true }).fill(record.hold_reason);
      await expect(drawer.getByTestId("precheck-HoldInvoice")).toHaveText("Pre-check passed", { timeout: 20_000 });
      await shot(page, testInfo, "g61-06-hold-precheck");

      const holdReply = page.waitForResponse((response) => isActionPost(response.url(), response.request().method()));
      await drawer.getByRole("button", { name: "Hold invoice", exact: true }).click();
      const holdAccepted = (await (await holdReply).json()) as { of_action_id: string };
      record.hold_of_action_id = holdAccepted.of_action_id;
      held = true;
      await expect(drawer.getByTestId("outcome-HoldInvoice")).toHaveText(/^Action EXECUTED/, { timeout: 60_000 });
      record.steps.push("hold executed");
      await shot(page, testInfo, "g61-07-hold-executed");

      // Release: the pre-check now passes, with an override reason.
      await drawer.getByRole("textbox", { name: "Override reason", exact: true }).fill(record.override_reason);
      await expect(drawer.getByTestId("precheck-ReleaseInvoice")).toHaveText("Pre-check passed", { timeout: 20_000 });
      await shot(page, testInfo, "g61-08-release-precheck");

      const releaseReply = page.waitForResponse((response) => isActionPost(response.url(), response.request().method()));
      await drawer.getByRole("button", { name: "Release invoice", exact: true }).click();
      const releaseAccepted = (await (await releaseReply).json()) as { of_action_id: string };
      record.release_of_action_id = releaseAccepted.of_action_id;
      await expect(drawer.getByTestId("outcome-ReleaseInvoice")).toHaveText(/^Action EXECUTED/, { timeout: 60_000 });
      released = true;
      record.steps.push("release executed");
      await shot(page, testInfo, "g61-09-release-executed");
    } finally {
      if (held && !released) {
        record.cleanup_release_of_action_id = await releaseThroughApi(
          page.request,
          target,
          `Gate 6 cleanup ${stamp}`,
        );
      }
      record.finished = released;
      writeJson("e2e.json", record);
    }
    expect(released, "the release did not reach EXECUTED").toBe(true);
  });
});
