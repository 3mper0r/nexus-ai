import AxeBuilder from "@axe-core/playwright";
import { type Browser, expect, type Page, test } from "@playwright/test";

/**
 * The production stack through Caddy over HTTPS (M6, D10). Users are created by
 * deploy/acceptance.sh with nexus-admin (sign-up is closed in production).
 */

const USER_A = process.env.DEPLOY_USER_A ?? "accept-a@example.com";
const USER_B = process.env.DEPLOY_USER_B ?? "accept-b@example.com";
const USER_C = process.env.DEPLOY_USER_C ?? "accept-c@example.com";
const PASSWORD = process.env.DEPLOY_PASSWORD ?? "";
const FIXTURE = "e2e/.tmp/handbook.pdf";
const PAGES = ["/", "/documents", "/search", "/search?q=records", "/chat", "/account", "/status"];

async function signIn(page: Page, email: string): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
}

async function newPage(browser: Browser, headers?: Record<string, string>): Promise<Page> {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, extraHTTPHeaders: headers });
  return context.newPage();
}

test("security headers, per-request CSP nonce and no CSP violations on any page", async ({ page }) => {
  const violations: string[] = [];
  page.on("console", (m) => {
    if (/Content Security Policy|Refused to/i.test(m.text())) violations.push(`${page.url()}: ${m.text()}`);
  });
  await signIn(page, USER_A);
  const nonces = new Set<string>();
  for (const path of PAGES) {
    const response = await page.goto(path);
    const headers = response?.headers() ?? {};
    const csp = headers["content-security-policy"] ?? "";
    expect(csp, path).toContain("'strict-dynamic'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).not.toMatch(/script-src[^;]*'unsafe-inline'/);
    nonces.add(/'nonce-([^']+)'/.exec(csp)?.[1] ?? "");
    expect(headers["x-content-type-options"]).toBe("nosniff");
    expect(headers["x-frame-options"]).toBe("DENY");
    expect(headers["referrer-policy"]).toBe("same-origin");
    expect(headers["strict-transport-security"]).toBeDefined();
    expect(headers["x-powered-by"]).toBeUndefined();
    expect(headers.server).toBeUndefined();
    expect(headers["cache-control"]).toContain("no-store");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  }
  expect(nonces.size, "a fresh nonce per response").toBe(PAGES.length);
  expect(violations).toEqual([]);
  const cookies = await page.context().cookies();
  const session = cookies.find((c) => c.name === "__Host-nexus_session");
  expect(session?.secure).toBe(true);
  expect(session?.httpOnly).toBe(true);
});

test("not-found and error paths carry the nonce on every script and hydrate (audit F2)", async ({ page }) => {
  // Regression: the 404 page was prerendered at build time, so its scripts had no nonce,
  // the CSP blocked all of them and the page never hydrated.
  const violations: string[] = [];
  page.on("console", (m) => {
    if (/Content Security Policy|Refused to/i.test(m.text())) violations.push(`${page.url()}: ${m.text()}`);
  });
  await signIn(page, USER_B);
  const paths = [
    "/no-such-page",
    "/documents/00000000-0000-0000-0000-000000000000",
    "/chat/00000000-0000-0000-0000-000000000000",
  ];
  for (const path of paths) {
    const response = await page.goto(path);
    const csp = response?.headers()["content-security-policy"] ?? "";
    const nonce = /'nonce-([^']+)'/.exec(csp)?.[1];
    expect(nonce, path).toBeTruthy();
    expect(response?.headers()["cache-control"]).toContain("no-store");
    // Scripts in the server-rendered HTML carry this response's nonce. (Chunks that
    // Next.js adds at runtime have none and are allowed by 'strict-dynamic'.)
    const html = await response!.text();
    const tags = html.match(/<script\b[^>]*>/g) ?? [];
    expect(tags.length, path).toBeGreaterThan(0);
    for (const tag of tags) expect(tag, path).toContain(`nonce="${nonce}"`);
    await expect(page.getByRole("heading", { level: 1, name: "This page does not exist" })).toBeVisible();
  }
  // Hydrated: client-side navigation works from the 404 page.
  await page.getByRole("link", { name: "Back to the overview" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  expect(violations).toEqual([]);
});

test("upload with the real embedding model, search with citations, chat without a key", async ({ page }) => {
  await signIn(page, USER_A);
  await page.goto("/documents");
  await page.locator('input[type="file"]').setInputFiles(FIXTURE);
  await page.getByRole("button", { name: "Upload and index" }).click();
  await expect(page.getByText("ready", { exact: true }).first()).toBeVisible({ timeout: 60_000 });
  await page.goto("/search?q=how+long+are+customer+records+kept");
  await expect(page.getByText(/three years/).first()).toBeVisible();
  await expect(page.getByText(/p\. 1|page 1/i).first()).toBeVisible();
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page.getByText(/need an Anthropic API key/i)).toBeVisible();
});

test("another account sees nothing of the first one", async ({ browser }) => {
  const page = await newPage(browser);
  await signIn(page, USER_B);
  await page.goto("/documents");
  await expect(page.getByText("Your library is empty")).toBeVisible();
  await page.goto("/search?q=customer+records");
  await expect(page.getByText("three years")).toHaveCount(0);
});

test("no serious accessibility violations on the deployed pages", async ({ page }) => {
  await signIn(page, USER_A);
  for (const path of PAGES) {
    await page.goto(path);
    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
    const serious = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(serious.map((v) => `${path} ${v.id}`)).toEqual([]);
  }
});

test("a password change over HTTPS ends the account's other sessions", async ({ browser }) => {
  const a = await newPage(browser);
  const b = await newPage(browser);
  await signIn(a, USER_C);
  await signIn(b, USER_C);
  await a.goto("/account");
  await a.getByLabel("Current password").fill(PASSWORD);
  await a.getByLabel("New password", { exact: true }).fill("a changed deploy phrase 88");
  await a.getByLabel("Repeat new password").fill("a changed deploy phrase 88");
  await a.getByRole("button", { name: "Change password" }).click();
  await expect(a.getByText("Password changed")).toBeVisible();
  await b.goto("/documents");
  await expect(b).toHaveURL(/\/login\?next=.*expired=1/);
  await expect(b.getByText("Your session ended")).toBeVisible();
  await a.goto("/documents");
  await expect(a.getByRole("heading", { level: 1, name: "Documents" })).toBeVisible();
  await a.context().close();
  await b.context().close();
});

// Last: it uses up this client IP's sign-in allowance on purpose.
test("forged forwarding headers cannot dodge the per-IP login throttle (A.2)", async ({ browser }) => {
  // The acceptance deployment allows 3 failures per client IP. Every attempt claims a
  // different IP in every forwarding header; if any of them were trusted, no attempt
  // would ever be throttled.
  const outcomes: string[] = [];
  for (let i = 0; i < 5; i++) {
    const forged = `198.51.100.${20 + i}`;
    const page = await newPage(browser, {
      "X-Forwarded-For": forged,
      "X-Real-IP": forged,
      Forwarded: `for=${forged}`,
      "X-Nexus-Client-IP": forged,
    });
    await page.goto("/login");
    await page.getByLabel("Email").fill(`unknown-${i}-${Date.now()}@example.com`);
    await page.getByLabel("Password").fill("not the password at all");
    await page.getByRole("button", { name: "Sign in" }).click();
    const alert = page.getByRole("alert").filter({ hasText: "Sign-in failed" });
    await expect(alert).toBeVisible();
    outcomes.push((await alert.innerText()).includes("Too many attempts") ? "throttled" : "rejected");
    await page.context().close();
  }
  expect(outcomes.slice(0, 3)).toEqual(["rejected", "rejected", "rejected"]);
  expect(outcomes[3]).toBe("throttled");
});
