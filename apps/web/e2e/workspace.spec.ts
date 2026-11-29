import { expect, test } from "@playwright/test";

import { FIXTURE, signUp, uploadHandbook } from "./helpers";

test("upload, search with page citations, and key facts", async ({ page }) => {
  await signUp(page);
  await uploadHandbook(page);

  await page.goto("/search?q=how+long+are+customer+records+kept");
  await expect(page.getByText(/three years/).first()).toBeVisible();
  await expect(page.getByText(/p\. 1|page 1/i).first()).toBeVisible();

  await page.goto("/documents");
  await page.getByRole("button", { name: /Key facts/ }).first().click();
  await page.getByRole("button", { name: "Extract" }).click();
  await expect(page.getByRole("region", { name: /Key facts of/ })).toContainText(/p\. \d|page \d/i);
});

test("RAG and agent answers stream with citations and a research trace", async ({ page }) => {
  await signUp(page);
  await uploadHandbook(page);
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}/);

  await page.getByLabel("Your question").fill("How long are customer records kept?");
  await page.getByRole("button", { name: "Ask" }).click();
  const log = page.getByRole("log", { name: "Conversation" });
  await expect(log).toContainText("Customer data is kept for a limited period", { timeout: 20_000 });
  await expect(log.getByRole("link", { name: /\[?1\]?|Source 1/ }).first()).toBeVisible();
  await expect(log).not.toContainText("<script>"); // raw HTML from a model is never rendered as markup

  await page.getByText("Agent", { exact: true }).click();
  await page.getByLabel("Your question").fill("Compare retention and deletion.");
  await page.getByRole("button", { name: "Research" }).click();
  await expect(log).toContainText(/search_documents|Searched|Research/i, { timeout: 20_000 });
});

test("an empty library explains the next step", async ({ page }) => {
  await signUp(page);
  await expect(page.getByText("Start by adding a document")).toBeVisible();
  await page.goto("/documents");
  await expect(page.getByText("Your library is empty")).toBeVisible();
});

test("a file chosen before the page is interactive is still uploaded", async ({ page }) => {
  // Regression (M5 audit): the change event fired before React listened, so the button
  // stayed disabled until the file was chosen again. Delay the JavaScript to force it.
  await signUp(page);
  await page.route("**/_next/static/chunks/**", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await route.continue();
  });
  await page.goto("/documents", { waitUntil: "commit" });
  const input = page.locator('input[type="file"]');
  await input.waitFor({ state: "attached" });
  await input.setInputFiles(FIXTURE); // before hydration
  await page.unrouteAll({ behavior: "ignoreErrors" });
  const submit = page.getByRole("button", { name: "Upload and index" });
  await expect(submit).toBeEnabled({ timeout: 15_000 });
  await expect(page.getByText("handbook.pdf").first()).toBeVisible();
});
