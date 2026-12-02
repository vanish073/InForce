import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

import type { Page } from "@playwright/test";

const require = createRequire(import.meta.url);
const AXE_SOURCE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");

export interface Violation {
  id: string;
  impact: string | null;
  help: string;
  targets: string[];
}

/** axe-core's violations for the page (or one element of it), with the nodes they apply to. */
export async function axeViolations(page: Page, selector = "body"): Promise<Violation[]> {
  await page.addScriptTag({ content: AXE_SOURCE });
  return page.evaluate(async (scope) => {
    interface Result {
      violations: { id: string; impact: string | null; help: string; nodes: { target: string[] }[] }[];
    }
    const axe = (window as unknown as { axe: { run: (context: Element) => Promise<Result> } }).axe;
    const root = document.querySelector(scope);
    if (!root) throw new Error(`nothing matches ${scope}`);
    // Storybook's a11y add-on runs axe on its own when a story renders, and axe allows one run at
    // a time: wait for that run to finish (only that error; anything else fails at once).
    let result: Result | undefined;
    for (let attempt = 0; result === undefined; attempt += 1) {
      try {
        result = await axe.run(root);
      } catch (error) {
        if (attempt >= 40 || !String(error).includes("Axe is already running")) throw error;
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
    }
    return result.violations.map((v) => ({ id: v.id, impact: v.impact, help: v.help, targets: v.nodes.map((n) => n.target.join(" ")) }));
  }, selector);
}
