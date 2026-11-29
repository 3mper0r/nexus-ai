import { expect, test } from "@playwright/test";

import { expectNoSeriousA11yViolations, signUp } from "./helpers";

test("the navigation collapses into a menu and the pages fit a phone", async ({ page }) => {
  await signUp(page);
  const menu = page.getByRole("button", { name: "Main menu" });
  await expect(menu).toBeVisible();
  await menu.click();
  await page.getByRole("link", { name: "Documents", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Documents" })).toBeVisible();
  for (const path of ["/", "/documents", "/search", "/chat", "/account"]) {
    await page.goto(path);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `${path} scrolls sideways`).toBeLessThanOrEqual(1);
  }
  await expectNoSeriousA11yViolations(page);
});

test("content reflows at 320 CSS pixels (WCAG 1.4.10)", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await signUp(page);
  for (const path of ["/", "/documents", "/search", "/chat", "/account", "/status"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow, `${path} scrolls sideways at 320 px`).toBeLessThanOrEqual(1);
  }
});
