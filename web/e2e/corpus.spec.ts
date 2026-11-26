import { expect, test } from "@playwright/test";

import type { ClausePage, DocumentList, DocumentSummary } from "../src/api/schema";

// ROADMAP Shift 05: "Clause trees for every section version load and render."
// Runs against the real API (`inforce serve` over the loaded corpus) with E2E_REAL_API=1. For each
// eCFR section version it opens the page, checks the first clause renders, then deep-links to the
// document's last clause, which the virtual list must reach, render and highlight. Records without
// text must show their empty state. Any console error fails the run.
//
// This checks correctness, with a generous limit (15 s) for a deep link so a stalled machine is
// not mistaken for a broken viewer. The time every deep link took is recorded and summarised
// (median, 95th percentile, maximum), so latency is reported, not hidden.

async function allSectionVersions(request: import("@playwright/test").APIRequestContext): Promise<DocumentSummary[]> {
  const found: DocumentSummary[] = [];
  let after: string | null = null;
  do {
    const response = await request.get("/api/documents", {
      params: { source_kind: "ecfr_section_version", limit: 200, ...(after ? { after } : {}) },
    });
    expect(response.ok()).toBe(true);
    const page = (await response.json()) as DocumentList;
    found.push(...page.items);
    after = page.next_after;
  } while (after !== null);
  return found;
}

test("every section version's clause tree loads and renders", async ({ page, request }) => {
  const documents = await allSectionVersions(request);
  expect(documents.length).toBe(357);
  const problems: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(`${page.url()}: ${message.text()}`);
  });
  page.on("pageerror", (error) => problems.push(`${page.url()}: ${error.message}`));
  page.on("requestfailed", (request) => problems.push(`request failed: ${request.url()} ${request.failure()?.errorText ?? ""}`));
  // What the page shows, for the failure message: enough to tell a stall from a wrong state.
  const state = () =>
    page.evaluate(() =>
      JSON.stringify({
        url: location.pathname + location.search,
        busy: [...document.querySelectorAll("[aria-busy]")].map((e) => e.getAttribute("aria-label")),
        region: document.querySelector('[role="region"]') !== null,
        paths: [...document.querySelectorAll("[data-path]")].map((e) => e.getAttribute("data-path")).slice(-8),
        current: document.querySelector('[aria-current="location"]')?.getAttribute("data-path") ?? null,
        alerts: [...document.querySelectorAll('[role="alert"]')].map((e) => e.textContent),
      }),
    );

  let rendered = 0;
  let withoutText = 0;
  const deepLinkMs: number[] = [];
  for (const doc of documents) {
    const url = `/documents/${doc.id}`;
    if (doc.parse_status !== "parsed") {
      await page.goto(url);
      await expect(page.getByText("No text", { exact: true }), doc.id).toBeVisible();
      withoutText += 1;
      continue;
    }
    // The document's last clause, from the API, to deep-link to.
    const lastResponse = await request.get(`/api/documents/${doc.id}/clauses`, {
      params: { offset: doc.clause_count - 1, limit: 1 },
    });
    const last = ((await lastResponse.json()) as ClausePage).items[0];
    expect(last, doc.id).toBeDefined();
    if (!last) continue;

    await page.goto(url);
    await expect(page.locator('[data-path=""]'), doc.id).toBeVisible();
    await expect(page.getByRole("listitem").first(), doc.id).toHaveAttribute("aria-setsize", String(doc.clause_count));

    const started = Date.now();
    await page.goto(`${url}?clause=${encodeURIComponent(last.path)}`);
    const target = page.locator(`[data-path="${last.path.replaceAll('"', '\\"')}"]`);
    try {
      await expect(target).toHaveAttribute("aria-current", "location", { timeout: 15_000 });
      deepLinkMs.push(Date.now() - started);
    } catch (error) {
      throw new Error(`${doc.id} last clause ${last.path}: ${await state()}\nproblems: ${JSON.stringify(problems)}`, { cause: error });
    }
    await expect(target, doc.id).toBeInViewport();
    rendered += 1;
  }
  console.log(`rendered ${rendered} clause trees; ${withoutText} records without text`);
  const sorted = [...deepLinkMs].sort((a, b) => a - b);
  const at = (q: number) => sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] ?? 0;
  console.log(`deep link to the last clause: median ${at(0.5)} ms, p95 ${at(0.95)} ms, max ${at(1)} ms`);
  expect(rendered + withoutText).toBe(documents.length);
  expect(problems).toEqual([]);
});
