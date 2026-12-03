import { expect, test } from "@playwright/test";

test("workbench loads and shows the title", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "P2P Control Tower" })).toBeVisible();
});
