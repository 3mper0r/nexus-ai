import { expect, test } from "@playwright/test";

import { signUp, uploadHandbook } from "./helpers";

test("another user's conversation and documents are invisible", async ({ browser }) => {
  const alice = await (await browser.newContext()).newPage();
  const bob = await (await browser.newContext()).newPage();
  await signUp(alice);
  await uploadHandbook(alice);
  await alice.goto("/chat");
  await alice.getByRole("button", { name: "New conversation" }).click();
  await expect(alice).toHaveURL(/\/chat\/[0-9a-f-]{36}/);
  const conversationUrl = alice.url();

  await signUp(bob);
  await bob.goto(conversationUrl);
  await expect(bob.getByRole("heading", { name: "This page does not exist" })).toBeVisible();
  await bob.goto("/documents");
  await expect(bob.getByText("Your library is empty")).toBeVisible();
  await bob.goto("/search?q=customer+records");
  await expect(bob.getByText("three years")).toHaveCount(0);
});

test("the streaming endpoint refuses requests without the page's CSRF token", async ({ page }) => {
  await signUp(page);
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}/);
  const id = page.url().split("/").pop();
  // Same origin and the session cookie, but no CSRF token: what a forged request can do.
  const response = await page.request.post(`/api/conversations/${id}/messages`, {
    headers: { Origin: "http://localhost:3200", "Content-Type": "application/json" },
    data: { content: "Spend the budget", mode: "rag" },
  });
  expect(response.status()).toBe(403);
  // A cross-site Origin is refused before anything else.
  const crossSite = await page.request.post(`/api/conversations/${id}/messages`, {
    headers: { Origin: "https://evil.example", "Content-Type": "application/json", "X-CSRF-Token": "x" },
    data: { content: "Spend the budget", mode: "rag" },
  });
  expect(crossSite.status()).toBe(403);
});
