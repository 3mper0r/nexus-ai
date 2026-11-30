import { expect, test } from "@playwright/test";

import { expectNoSeriousA11yViolations, signOut, signUp, uploadHandbook } from "./helpers";

/**
 * Automated accessibility checks (axe, WCAG 2.2 A/AA rules it can test) and keyboard
 * flows. They cover a subset of WCAG; the manual checks are listed in the M5 report.
 */

test("sign-in and sign-up pages", async ({ page }) => {
  await page.goto("/login");
  await expectNoSeriousA11yViolations(page);
  await page.goto("/register");
  await expectNoSeriousA11yViolations(page);
});

test("every workspace page", async ({ page }) => {
  await signUp(page);
  await uploadHandbook(page);
  for (const path of ["/", "/documents", "/search", "/search?q=records", "/chat", "/account", "/status"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expectNoSeriousA11yViolations(page);
  }
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}/);
  await expectNoSeriousA11yViolations(page);
});

test("keyboard: skip link, navigation and the account menu", async ({ page }) => {
  await signUp(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#main$/);

  const menu = page.getByRole("button", { name: /account menu/ });
  await menu.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("link", { name: "Account and sessions" })).toBeVisible();
  await page.getByRole("link", { name: "Account and sessions" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

  await signOut(page);
});

test("sign-in works with the keyboard only", async ({ page }) => {
  const email = await signUp(page);
  await signOut(page);
  await page.goto("/login");
  await expect(page.getByLabel("Email")).toBeFocused(); // focused once the form is interactive
  await page.keyboard.type(email);
  await page.keyboard.press("Tab");
  await page.keyboard.type("violet tractor under the 4 moons");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
});

test("forced colors keep buttons, the current page and the selected mode visible", async ({ page }) => {
  // Emulation proves the rules apply; how it looks in Windows high contrast is a manual check.
  await page.emulateMedia({ forcedColors: "active" });
  await signUp(page);
  const primary = page.getByRole("link", { name: "Ask your documents" });
  await expect(primary).toBeVisible();
  const current = page.getByRole("link", { name: "Overview", exact: true }).first();
  expect(await current.evaluate((el) => getComputedStyle(el).textDecorationLine)).toContain("underline");
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}/);
  const ask = page.getByRole("button", { name: "Ask" });
  expect(await ask.evaluate((el) => getComputedStyle(el).borderTopWidth)).toBe("1px");
  const mode = page.locator("label", { hasText: "RAG" });
  expect(await mode.evaluate((el) => getComputedStyle(el).outlineStyle)).toBe("solid");
  // No axe run here: under forced colors the system palette replaces ours, and axe's
  // contrast rule then measures emulated system colors (the user's theme decides).
});

test("content reflows at 200 % zoom on a desktop (1280 px at 200 % = 640 px)", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  await signUp(page);
  for (const path of ["/", "/documents", "/search", "/chat", "/account", "/status"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `${path} scrolls sideways at 200 % zoom`).toBeLessThanOrEqual(1);
  }
});

test.describe("user style overrides", () => {
  // A user's own stylesheet (as a bookmarklet or extension applies it) is not subject to
  // the page's CSP; Playwright's injected <style> is, so the test bypasses it (M6).
  test.use({ bypassCSP: true });

test("text spacing overrides do not break the layout (WCAG 1.4.12)", async ({ page }) => {
  await signUp(page);
  for (const path of ["/", "/documents", "/search", "/chat", "/account", "/status"]) {
    await page.goto(path);
    await page.addStyleTag({
      content:
        "* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; } p { margin-bottom: 2em !important; }",
    });
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `${path} overflows with text spacing`).toBeLessThanOrEqual(1);
  }
});
});
