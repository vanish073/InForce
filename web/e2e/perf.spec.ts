import { expect, test } from "@playwright/test";

import { SYNTHETIC_ID, mockApi } from "./mockApi";

// DESIGN §16.2 / ROADMAP Shift 05: a 10,000-clause document scrolls with no long task over 50 ms.
// The Long Tasks API reports exactly the tasks longer than 50 ms, so the budget is: no entries.

declare global {
  interface Window {
    __longTasks: { start: number; duration: number }[];
    __frames: unknown[];
  }
}

const TOTAL = 10_000;

test("a 10,000-clause document scrolls with no long task", async ({ page }) => {
  await mockApi(page, { [SYNTHETIC_ID]: TOTAL });
  await page.goto(`/documents/${SYNTHETIC_ID}`);
  const scroller = page.getByRole("region", { name: "Clauses" });
  await expect(page.locator('[data-path="p1"]')).toBeVisible();
  await expect(page.getByText("10,000 clauses", { exact: true })).toBeVisible();

  // Observe from here on: page load and the first render are not part of the scroll budget.
  await page.evaluate(() => {
    window.__longTasks = [];
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) window.__longTasks.push({ start: entry.startTime, duration: entry.duration });
    }).observe({ type: "longtask" });
    // Long animation frames (Chromium) say what a slow frame spent its time on, for diagnosis.
    window.__frames = [];
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) window.__frames.push(entry.toJSON());
    }).observe({ type: "long-animation-frame" });
  });
  // Control: 3 s of doing nothing. Long tasks here come from the machine (CPU starvation,
  // swapping), not from the app; they are reported so a failure can be told apart from noise.
  await page.waitForTimeout(3000);
  const idle = await page.evaluate(() => window.__longTasks.splice(0));
  console.log(`long tasks while idle (control): ${idle.length}`, JSON.stringify(idle));

  // The scrolling runs inside the page, one step per animation frame, so the harness adds no
  // delay between steps and the browser does exactly what a fast reader would make it do.
  // 1. Wheel-speed scrolling: 300 frames, 400px each (24,000 px/s at 60 fps), down then up.
  await scroller.evaluate(async (el) => {
    const frame = () => new Promise<void>((resolve) => requestAnimationFrame(() => { resolve(); }));
    for (let i = 0; i < 300; i++) {
      el.scrollTop += i < 150 ? 400 : -400;
      await frame();
    }
  });
  // 2. Scrollbar drags: 20 jumps across the whole document, each to rows never rendered before,
  //    with a moment for the page to load and the rows to render and measure.
  await scroller.evaluate(async (el) => {
    const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
    for (let i = 1; i <= 20; i++) {
      el.scrollTop = ((i * 7) % 20) / 20 * (el.scrollHeight - el.clientHeight);
      await wait(150);
    }
    el.scrollTop = 0;
    await wait(300);
  });
  // 3. A few real wheel events through the browser's input pipeline.
  await scroller.hover();
  for (let step = 0; step < 10; step++) await page.mouse.wheel(0, 800);
  await page.waitForTimeout(300);

  // The end of the document was reached and rendered.
  await scroller.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect(page.locator(`[data-path="p${TOTAL - 1}"]`)).toBeInViewport();

  const longTasks = await page.evaluate(() => window.__longTasks);
  console.log(`long tasks while scrolling: ${longTasks.length}`, JSON.stringify(longTasks));
  if (longTasks.length > 0) {
    // Diagnosis: the long animation frames that overlap the long tasks, and what they ran.
    const frames = await page.evaluate((tasks) => {
      interface Frame { startTime: number; duration: number; renderStart: number; styleAndLayoutStart: number; blockingDuration: number;
        scripts: { duration: number; invoker: string; sourceFunctionName: string; forcedStyleAndLayoutDuration: number }[] }
      return (window.__frames as Frame[])
        .filter((f) => tasks.some((t) => f.startTime < t.start + t.duration && t.start < f.startTime + f.duration))
        .map((f) => ({ start: Math.round(f.startTime), duration: Math.round(f.duration), blocking: Math.round(f.blockingDuration),
          scriptMs: Math.round(f.scripts.reduce((a, x) => a + x.duration, 0)),
          renderMs: Math.round(f.startTime + f.duration - f.renderStart), styleLayoutMs: Math.round(f.startTime + f.duration - f.styleAndLayoutStart),
          scripts: f.scripts.map((x) => `${x.invoker}:${x.sourceFunctionName}:${Math.round(x.duration)}ms/forced${Math.round(x.forcedStyleAndLayoutDuration)}`) }));
    }, longTasks);
    console.log("LOAF", JSON.stringify(frames));
  }
  expect(longTasks, "tasks over 50 ms while scrolling").toEqual([]);
});

test("rows keep their place while estimates become measurements (scroll anchoring)", async ({ page }) => {
  await mockApi(page, { [SYNTHETIC_ID]: TOTAL });
  await page.goto(`/documents/${SYNTHETIC_ID}?clause=p5000`);
  const target = page.locator('[data-path="p5000"]');
  await expect(target).toHaveAttribute("aria-current", "location");
  const scroller = page.getByRole("region", { name: "Clauses" });
  await page.waitForTimeout(500); // the rows around the target load and get measured

  // Where the target sits in the list, and how much measured content is rendered above it.
  const layout = () =>
    scroller.evaluate((el) => {
      const box = el.getBoundingClientRect();
      const row = el.querySelector('[data-path="p5000"]');
      const first = el.querySelector("[data-index]");
      if (!row || !first) throw new Error("rows missing");
      return {
        target: row.getBoundingClientRect().top - box.top,
        measuredAbove: row.getBoundingClientRect().top - first.getBoundingClientRect().top,
      };
    });
  const before = await layout();
  expect(Math.abs(before.target)).toBeLessThan(2); // the jump put the clause at the top
  expect(before.measuredAbove).toBeGreaterThan(40);

  // Scroll up into rows that are already measured. The rows that now render are above the
  // viewport and start as estimates; when they are measured, anchoring must keep the view still,
  // so the target ends up exactly as far down as we scrolled.
  const distance = Math.floor(before.measuredAbove / 2);
  await scroller.evaluate((el, by) => {
    el.scrollTop -= by;
  }, distance);
  await page.waitForTimeout(500);
  const after = await layout();
  expect(Math.abs(after.target - distance)).toBeLessThan(2);
});
