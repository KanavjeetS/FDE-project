// G6.4 (PHASE_6_PLAN section 2): browser p95 under 1 second. Thirty fresh page loads of /inbox, each in a
// new browser context (empty cache, no page state), signed in as mia.manager through the session cookie.
// The time runs from just before navigation to the first group row being visible. p95 is the
// nearest-rank value, so with thirty samples it is the 29th smallest. Runs alone (workers: 1).
import { expect, test } from "@playwright/test";
import { baseUrl, signIn, writeJson } from "./gate6-helpers";

const LOADS = 30;
const BOUND_MS = 1000;
const MANAGER = "mia.manager";

function nearestRank(values: number[], percent: number): number {
  const ordered = [...values].sort((a, b) => a - b);
  const rank = Math.max(1, Math.ceil((percent / 100) * ordered.length));
  const value = ordered[rank - 1];
  if (value === undefined) {
    throw new Error("no samples");
  }
  return value;
}

test("G6.4 browser inbox p95 is under 1 s over 30 fresh loads", async ({ browser }) => {
  test.setTimeout(600_000);
  const signedIn = await browser.newContext({ baseURL: baseUrl() });
  const first = await signedIn.newPage();
  await signIn(first, MANAGER);
  const session = await signedIn.storageState();
  await signedIn.close();

  const samples: number[] = [];
  for (let load = 0; load < LOADS; load++) {
    const context = await browser.newContext({ baseURL: baseUrl(), storageState: session });
    const page = await context.newPage();
    const started = Date.now();
    await page.goto("/inbox");
    await page.getByTestId("inbox-group-row").first().waitFor({ state: "visible", timeout: 30_000 });
    samples.push(Date.now() - started);
    await context.close();
  }

  const p50 = nearestRank(samples, 50);
  const p95 = nearestRank(samples, 95);
  writeJson("perf-browser.json", {
    check: "G6.4",
    endpoint: "/inbox first group row visible",
    loads: LOADS,
    samples_ms: samples,
    p50_ms: p50,
    p95_ms: p95,
    max_ms: Math.max(...samples),
    bound_ms: BOUND_MS,
    passed: p95 < BOUND_MS,
    measured_at: new Date().toISOString(),
  });
  expect(p95, `browser p95 ${String(p95)} ms is not under ${String(BOUND_MS)} ms`).toBeLessThan(BOUND_MS);
});
