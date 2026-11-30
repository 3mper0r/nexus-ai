import { defineConfig, devices } from "@playwright/test";

/**
 * Browser end-to-end tests (M5, ADR 0035). No API key and no paid calls: the API runs
 * `tests.e2e.demo_app` (real FastAPI, PostgreSQL, sessions, ownership, retrieval,
 * citations and SSE; scripted answer, agent and extraction models) against a throwaway
 * `<db>_e2e` database, and the web app runs as a production build.
 *
 * Local: `make e2e` (needs `make db-up`). Uses the installed Chrome when
 * PLAYWRIGHT_CHANNEL=chrome (Playwright's own Chromium is not available on every
 * distribution); CI installs Playwright's Chromium.
 */

const API_PORT = 8100;
const WEB_PORT = 3200;
const FIXTURE = "e2e/.tmp/handbook.pdf";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false, // one shared backend; tests create their own users
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: { timeout: 10_000 },
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://localhost:${WEB_PORT}`,
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    trace: "retain-on-failure",
  },
  projects: [
    // e2e/deploy runs against the deployed stack (playwright.deploy.config.ts), not here.
    { name: "desktop", use: { ...devices["Desktop Chrome"] }, testIgnore: [/mobile\.spec\.ts/, /deploy\//] },
    { name: "mobile", use: { ...devices["Pixel 7"] }, testMatch: /mobile\.spec\.ts/ },
  ],
  webServer: [
    {
      command:
        `cd ../api && uv run --env-file ../../.env python -m tests.e2e.prepare ../web/${FIXTURE} && ` +
        `POSTGRES_DB=nexus_e2e NEXUS_DEMO_FAKE_EMBEDDER=1 ANTHROPIC_API_KEY= ` +
        `uv run --env-file ../../.env uvicorn tests.e2e.demo_app:create_demo_app --factory ` +
        `--host 127.0.0.1 --port ${API_PORT}`,
      url: `http://127.0.0.1:${API_PORT}/api/v1/health/ready`,
      timeout: 120_000,
      reuseExistingServer: Boolean(process.env.E2E_REUSE),
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      command: `npm run build && npx next start --port ${WEB_PORT}`,
      url: `http://localhost:${WEB_PORT}/login`,
      timeout: 240_000,
      reuseExistingServer: Boolean(process.env.E2E_REUSE),
      env: { API_BASE_URL: `http://127.0.0.1:${API_PORT}`, API_TIMEOUT_MS: "10000" },
    },
  ],
});
