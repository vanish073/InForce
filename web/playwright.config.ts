import { defineConfig, devices } from "@playwright/test";

// Three kinds of end-to-end test:
// * "mocked": the built app against an API mocked with page.route (deterministic, CI-safe):
//   the viewer flows and the 10,000-clause scroll performance budget.
// * "storybook": every component story in the built Storybook, checked with axe-core
//   (needs `npm run build-storybook`).
// * "corpus": the built app against the real API over MongoDB (`inforce serve` on port 8000,
//   which `vite preview` proxies). Opt-in with E2E_REAL_API=1, since it needs the loaded corpus.
const realApi = process.env.E2E_REAL_API === "1";

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:4173",
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
    viewport: { width: 1280, height: 900 },
  },
  projects: [
    { name: "mocked", testIgnore: /(corpus|storybook\.a11y)\.spec\.ts/ },
    { name: "storybook", testMatch: /storybook\.a11y\.spec\.ts/, use: { baseURL: "http://localhost:6006" } },
    ...(realApi ? [{ name: "corpus", testMatch: /corpus\.spec\.ts/, timeout: 30 * 60_000 }] : []),
  ],
  webServer: [
    {
      command: "npx vite preview --port 4173 --strictPort",
      url: "http://localhost:4173",
      reuseExistingServer: !process.env.CI,
    },
    {
      command: "npx vite preview --outDir storybook-static --port 6006 --strictPort",
      url: "http://localhost:6006",
      reuseExistingServer: !process.env.CI,
    },
  ],
});
