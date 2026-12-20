// G6.5 (PHASE_6_PLAN section 2): WCAG 2.1 AA with axe-core on login, inbox, drawer open, supplier,
// purchase order and admin pages: no serious or critical violation (every violation is recorded), and
// the exception drawer is fully keyboard operable (Tab stays inside, Escape closes, focus returns to the
// element that opened it).
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { openInboxAtTarget, readTarget, signIn, writeJson } from "./gate6-helpers";
import type { Target } from "./gate6-helpers";

const MANAGER = "mia.manager";
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const DRAWER = '[data-testid="exception-drawer"]';

interface Violation {
  id: string;
  impact: string | null | undefined;
  nodes: number;
}

async function auditPage(page: Page, label: string): Promise<void> {
  const result = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  const violations: Violation[] = result.violations.map((violation) => ({
    id: violation.id,
    impact: violation.impact,
    nodes: violation.nodes.length,
  }));
  writeJson(`axe-${label}.json`, {
    check: "G6.5",
    page: label,
    tags: TAGS,
    violations,
    measured_at: new Date().toISOString(),
  });
  const blocking = result.violations
    .filter((violation) => violation.impact === "serious" || violation.impact === "critical")
    .map((violation) => `${violation.id} (${violation.impact ?? "unknown"}, ${String(violation.nodes.length)} nodes)`);
  expect(blocking, `${label}: serious or critical WCAG 2.1 AA violations`).toEqual([]);
}

async function openDrawer(page: Page, target: Target): Promise<void> {
  await openInboxAtTarget(page, target);
  await page.getByRole("button", { name: `Open PO ${target.po_id}`, exact: true }).click();
  await page.getByRole("button", { name: `Open exception ${target.exception_id}`, exact: true }).click();
  await expect(page.getByRole("dialog", { name: `Exception ${target.exception_id}`, exact: true })).toBeVisible();
}

test.describe("G6.5 accessibility", () => {
  test("login page has no serious or critical violation", async ({ page }) => {
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: "Sign in", exact: true })).toBeVisible();
    await auditPage(page, "login");
  });

  test("inbox, drawer, supplier, purchase order and admin pages have no serious or critical violation", async ({
    page,
  }) => {
    test.setTimeout(240_000);
    const target = readTarget();
    await signIn(page, MANAGER);
    await openInboxAtTarget(page, target);
    await expect(page.getByRole("table", { name: "Exception inbox", exact: true })).toBeVisible();
    await auditPage(page, "inbox");

    await openDrawer(page, target);
    await auditPage(page, "drawer");
    await page.keyboard.press("Escape");

    await page.goto(`/purchase-orders/${target.po_id}`);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(target.po_id);
    await auditPage(page, "purchase-order");

    const po = (await (await page.request.get(`/api/purchase-orders/${target.po_id}`)).json()) as {
      po: { supplier_id: string | null };
    };
    if (po.po.supplier_id !== null) {
      await page.goto(`/suppliers/${po.po.supplier_id}`);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await auditPage(page, "supplier");
    }

    await page.goto("/admin");
    await expect(page.getByRole("heading", { name: "Admin", exact: true })).toBeVisible();
    await auditPage(page, "admin");
  });

  test("the exception drawer is fully keyboard operable", async ({ page }) => {
    test.setTimeout(180_000);
    const target = readTarget();
    await signIn(page, MANAGER);
    await openInboxAtTarget(page, target);

    const group = page.getByRole("button", { name: `Open PO ${target.po_id}`, exact: true });
    await group.focus();
    await page.keyboard.press("Enter");
    const opener = page.getByRole("button", { name: `Open exception ${target.exception_id}`, exact: true });
    await expect(opener).toBeVisible();
    await opener.focus();
    await page.keyboard.press("Enter");

    const dialog = page.locator(DRAWER);
    await expect(dialog).toBeVisible();
    const focusInside = (): Promise<boolean> =>
      page.evaluate((selector: string) => {
        const drawer = document.querySelector(selector);
        return drawer !== null && drawer.contains(document.activeElement);
      }, DRAWER);

    expect(await focusInside(), "focus did not move into the drawer").toBe(true);
    for (let step = 0; step < 40; step++) {
      await page.keyboard.press("Tab");
      expect(await focusInside(), `Tab left the drawer at step ${String(step)}`).toBe(true);
    }
    for (let step = 0; step < 40; step++) {
      await page.keyboard.press("Shift+Tab");
      expect(await focusInside(), `Shift+Tab left the drawer at step ${String(step)}`).toBe(true);
    }

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    const restored = await opener.evaluate((element) => element === document.activeElement);
    expect(restored, "focus did not return to the element that opened the drawer").toBe(true);
    writeJson("keyboard-drawer.json", {
      check: "G6.5",
      tab_presses: 40,
      shift_tab_presses: 40,
      focus_stayed_inside: true,
      escape_closed: true,
      focus_returned_to_opener: restored,
      measured_at: new Date().toISOString(),
    });
  });
});
