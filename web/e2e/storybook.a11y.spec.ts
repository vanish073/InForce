import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

import { axeViolations } from "./axe";

// Every component story, checked with axe-core (the engine of Storybook's a11y add-on) in the
// light and the dark theme. Needs a built Storybook: `npm run build-storybook`.

interface IndexEntry {
  id: string;
  type: string;
}
const index = JSON.parse(readFileSync(new URL("../storybook-static/index.json", import.meta.url), "utf8")) as {
  entries: Record<string, IndexEntry>;
};
const stories = Object.values(index.entries).filter((entry) => entry.type === "story");

test("the Storybook build has stories", () => {
  expect(stories.length).toBeGreaterThanOrEqual(15);
});

for (const scheme of ["light", "dark"] as const) {
  for (const story of stories) {
    test(`${story.id} has no accessibility violations (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.goto(`/iframe.html?id=${story.id}&viewMode=story`);
      await page.locator("#storybook-root > *").first().waitFor();
      const violations = await axeViolations(page, "#storybook-root");
      expect(violations).toEqual([]);
    });
  }
}
