import { expect, test } from "@playwright/test";

// Smoke test of a deployed InForce (one container: API + workbench): run with
// E2E_BASE_URL=https://your-app.onrender.com npx playwright test --project=deployed
// Any console error fails it, including a content-security-policy violation.

test("the deployed app boots, lists documents and renders a clause tree", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));

  const health = await request.get("/api/health");
  expect(health.ok()).toBe(true);
  const { documents } = (await health.json()) as { documents: number };

  await page.goto("/");
  await expect(page).toHaveURL(/\/documents$/);
  await expect(page.getByRole("heading", { name: "Documents" })).toBeVisible();
  await expect(page.getByText(documents === 1 ? "1 document" : `${documents} documents`)).toBeVisible();

  if (documents > 0) {
    await page.getByLabel("Search id, citation or title").fill("1010.380");
    await page.getByLabel("Search id, citation or title").press("Enter");
    const link = page.getByRole("listitem").getByRole("link").first();
    await link.click();
    await expect(page.locator('[data-path=""]')).toBeVisible();
    await expect(page.getByRole("region", { name: "Clauses" })).toBeVisible();
  }
  expect(errors).toEqual([]);
});
