// Shared helpers of the Gate 6 browser checks (PHASE_6_PLAN section 2). No secret is printed or stored:
// the session cookie stays in the browser context, and only user codes and ids reach the evidence files.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import type { APIRequestContext, Locator, Page, TestInfo } from "@playwright/test";

export const EVIDENCE_DIR = fileURLToPath(new URL("../../data/work/gate6/", import.meta.url));

export interface Target {
  exception_id: string;
  po_id: string;
  invoice_key: string;
  erp_name: string;
  inbox_index: number;
  page_index: number;
  cursor: string | null;
}

interface InboxBody {
  groups: { po_id: string }[];
  next_cursor: string | null;
}

export function baseUrl(): string {
  return process.env.E2E_BASE_URL ?? "http://localhost:5173";
}

export function evidencePath(name: string): string {
  mkdirSync(EVIDENCE_DIR, { recursive: true });
  return path.join(EVIDENCE_DIR, name);
}

export function readTarget(): Target {
  const file = evidencePath("target.json");
  if (!existsSync(file)) {
    throw new Error("no target.json: run make gate6 (tests/gate6/pick_target.py writes it)");
  }
  return JSON.parse(readFileSync(file, "utf8")) as Target;
}

export function writeJson(name: string, data: unknown): void {
  writeFileSync(evidencePath(name), `${JSON.stringify(data, null, 2)}\n`, "utf8");
}

// A full-page screenshot into data/work/gate6/, also attached to the test report.
export async function shot(page: Page, testInfo: TestInfo, name: string): Promise<void> {
  const file = evidencePath(`${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  await testInfo.attach(name, { path: file, contentType: "image/png" });
}

export async function signIn(page: Page, userCode: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Person", { exact: true }).selectOption(userCode);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Exception inbox", exact: true })).toBeVisible();
}

async function visibleWithin(locator: Locator, ms: number): Promise<boolean> {
  try {
    await locator.waitFor({ state: "visible", timeout: ms });
    return true;
  } catch {
    return false;
  }
}

// The cursor of the inbox page that holds the PO's group (null for the first page), read through the
// same API the page uses. Undefined when no page holds it.
export async function cursorOfPageHolding(
  request: APIRequestContext,
  poId: string,
): Promise<string | null | undefined> {
  let cursor: string | null = null;
  for (let guard = 0; guard < 5000; guard++) {
    const query = cursor === null ? "/api/inbox?limit=50" : `/api/inbox?limit=50&cursor=${encodeURIComponent(cursor)}`;
    const response = await request.get(query);
    if (!response.ok()) {
      throw new Error(`the inbox page answered ${String(response.status())}`);
    }
    const body = (await response.json()) as InboxBody;
    if (body.groups.some((group) => group.po_id === poId)) {
      return cursor;
    }
    if (body.next_cursor === null) {
      return undefined;
    }
    cursor = body.next_cursor;
  }
  return undefined;
}

// Opens the inbox page that holds the target's group. The cursor the picker recorded is tried first;
// when the group is not there (a logic run moved it), the API finds the page and the page opens it.
export async function openInboxAtTarget(page: Page, target: Target): Promise<void> {
  const group = page.getByRole("button", { name: `Open PO ${target.po_id}`, exact: true });
  const recorded = target.cursor === null ? "/inbox" : `/inbox?cursor=${encodeURIComponent(target.cursor)}`;
  await page.goto(recorded);
  if (await visibleWithin(group, 10_000)) {
    return;
  }
  const cursor = await cursorOfPageHolding(page.request, target.po_id);
  if (cursor === undefined) {
    throw new Error("the target's purchase order is not in the inbox");
  }
  await page.goto(cursor === null ? "/inbox" : `/inbox?cursor=${encodeURIComponent(cursor)}`);
  await expect(group).toBeVisible({ timeout: 30_000 });
}
