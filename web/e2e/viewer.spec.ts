import { expect, test } from "@playwright/test";

import { axeViolations } from "./axe";
import { SYNTHETIC_ID, mockApi } from "./mockApi";

test("the list links to a document whose clauses render", async ({ page }) => {
  await mockApi(page, { [SYNTHETIC_ID]: 500 });
  await page.goto("/");
  await expect(page).toHaveURL(/\/documents$/);
  await expect(page.getByRole("heading", { name: "Documents" })).toBeVisible();
  await expect(page.getByText("1 document")).toBeVisible();
  await page.getByRole("link", { name: "§ 9999.1 Synthetic section" }).click();
  await expect(page).toHaveURL(new RegExp(`/documents/${SYNTHETIC_ID}$`));
  await expect(page.getByRole("heading", { level: 1, name: "§ 9999.1 Synthetic section" })).toBeVisible();
  await expect(page.locator('[data-path=""]')).toContainText("A synthetic section of 10,000 clauses");
  await expect(page.getByRole("listitem").first()).toHaveAttribute("aria-setsize", "500");
});

test("filters live in the URL", async ({ page }) => {
  const api = await mockApi(page, { [SYNTHETIC_ID]: 10 });
  await page.goto("/documents");
  await page.getByLabel("Kind").selectOption("proposed_rule");
  await expect(page).toHaveURL(/kind=proposed_rule/);
  await page.getByLabel("Search id, citation or title").fill("1010.380");
  await page.getByLabel("Search id, citation or title").press("Enter");
  await expect(page).toHaveURL(/q=1010\.380/);
  await expect.poll(() => api.requests.some((r) => r.includes("kind=proposed_rule") && r.includes("q=1010.380"))).toBe(true);
});

test("go to a clause path, and deep links", async ({ page }) => {
  await mockApi(page, { [SYNTHETIC_ID]: 3000 });
  await page.goto(`/documents/${SYNTHETIC_ID}`);
  await page.getByLabel("Go to clause path").fill("p2500");
  await page.getByRole("button", { name: "Go" }).click();
  const target = page.locator('[data-path="p2500"]');
  await expect(target).toBeVisible();
  await expect(target).toHaveAttribute("aria-current", "location");
  await expect(page).toHaveURL(/clause=p2500/);
  await page.getByLabel("Go to clause path").fill("p999999");
  await page.getByRole("button", { name: "Go" }).click();
  await expect(page.getByText("No clause “p999999” in this document.")).toBeVisible();

  await page.goto(`/documents/${SYNTHETIC_ID}?clause=p2999`);
  await expect(page.locator('[data-path="p2999"]')).toHaveAttribute("aria-current", "location");
});

test("an unknown document and an unknown page say so", async ({ page }) => {
  await mockApi(page, {});
  await page.goto("/documents/fr:does-not-exist");
  await expect(page.getByRole("alert")).toContainText("Document not available");
  await expect(page.getByRole("alert")).toContainText("DOCUMENT_NOT_FOUND");
  await page.goto("/nowhere");
  await expect(page.getByText("Page not found")).toBeVisible();
});

for (const scheme of ["light", "dark"] as const) {
  test(`the routes have no accessibility violations (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await mockApi(page, { [SYNTHETIC_ID]: 500 });
    await page.goto("/documents");
    await expect(page.getByText("1 document")).toBeVisible();
    expect(await axeViolations(page), "/documents").toEqual([]);
    await page.goto(`/documents/${SYNTHETIC_ID}?clause=p40`);
    await expect(page.locator('[data-path="p40"]')).toHaveAttribute("aria-current", "location");
    expect(await axeViolations(page), "document page").toEqual([]);
    await page.goto("/nowhere");
    await expect(page.getByText("Page not found")).toBeVisible();
    expect(await axeViolations(page), "not found").toEqual([]);
  });
}
