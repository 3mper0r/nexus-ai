import { defineConfig, devices } from "@playwright/test";

/**
 * Deployed-stack acceptance (M6, D10): the production images behind Caddy over HTTPS.
 * Started by deploy/acceptance.sh, which brings up an isolated deployment, creates the
 * two users and passes DEPLOY_* variables. No dev servers, no API key, no paid calls.
 */
export default defineConfig({
  testDir: "e2e/deploy",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never", outputFolder: "playwright-report-deploy" }]] : "list",
  use: {
    baseURL: process.env.DEPLOY_BASE_URL ?? "https://localhost:28443",
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    ignoreHTTPSErrors: true, // Caddy's local CA (localhost); a real domain has a public certificate
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
  },
});
