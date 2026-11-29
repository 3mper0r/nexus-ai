import { expect, test } from "@playwright/test";

import { alertWith, PASSWORD, signIn, signOut, signUp, uniqueEmail, uploadHandbook } from "./helpers";

test("sign up, sign out and sign in again", async ({ page }) => {
  const email = await signUp(page);
  await expect(page.getByText(email).first()).toBeVisible();
  await signOut(page);
  await signIn(page, email.toUpperCase()); // emails are normalised
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
});

test("a wrong password and an unknown account get the same answer", async ({ page }) => {
  const email = await signUp(page);
  await signOut(page);
  await signIn(page, email, "not the right password at all");
  const wrong = await alertWith(page, "Sign-in failed").innerText();
  await signIn(page, uniqueEmail("nobody"), "not the right password at all");
  const unknown = await alertWith(page, "Sign-in failed").innerText();
  expect(wrong).toBe(unknown);
  expect(wrong).toContain("Invalid email or password.");
});

test("signed-out visitors are sent to sign-in and come back afterwards", async ({ page }) => {
  const email = await signUp(page);
  await signOut(page);
  await page.goto("/documents");
  await expect(page).toHaveURL(/\/login\?next=%2Fdocuments/);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Documents" })).toBeVisible();
});

test("no next URL redirects off-site", async ({ page }) => {
  // Regression (M5 audit A2): "/\t/evil.example" passed the prefix checks, and the
  // browser, which strips tabs, followed it to evil.example.
  const email = await signUp(page);
  await signOut(page);
  for (const next of [
    "https://evil.example/steal",
    "//evil.example/steal",
    "/\t/evil.example/steal",
    "/\n/evil.example/steal",
    "/\\evil.example/steal",
    "/\\/evil.example/steal",
    "/ /evil.example",
  ]) {
    await page.goto(`/login?next=${encodeURIComponent(next)}`);
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page, JSON.stringify(next)).toHaveURL(/^http:\/\/localhost:3200\/$/);
    await signOut(page);
  }
});

test("changing the password signs out the other browser", async ({ browser }) => {
  const first = await browser.newContext();
  const second = await browser.newContext();
  const a = await first.newPage();
  const b = await second.newPage();
  const email = await signUp(a);
  await signIn(b, email);
  await expect(b.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();

  await a.goto("/account");
  await a.getByLabel("Current password").fill(PASSWORD);
  await a.getByLabel("New password", { exact: true }).fill("a brand new phrase 77");
  await a.getByLabel("Repeat new password").fill("a brand new phrase 77");
  await a.getByRole("button", { name: "Change password" }).click();
  await expect(a.getByText("Password changed")).toBeVisible();

  await b.goto("/documents");
  await expect(b).toHaveURL(/\/login\?next=.*expired=1/);
  await expect(b.getByText("Your session ended")).toBeVisible();
  await first.close();
  await second.close();
});

test("the session cookie is HttpOnly and never readable by page scripts", async ({ page, context }) => {
  await signUp(page);
  const cookies = await context.cookies();
  const session = cookies.find((c) => c.name.endsWith("nexus_session"));
  expect(session?.httpOnly).toBe(true);
  expect(session?.sameSite).toBe("Lax");
  expect(await page.evaluate(() => document.cookie)).not.toContain("nexus_session");
});

test("signing out removes the session cookie and another user sees only their data", async ({
  page,
  context,
}) => {
  // Regression (M5 audit A3): the __Host- cookie survived logout (deletion without Secure).
  await signUp(page);
  await uploadHandbook(page);
  await page.goto("/documents");
  await expect(page.getByText("handbook.pdf").first()).toBeVisible();
  await signOut(page);
  const after = await context.cookies();
  expect(after.filter((c) => c.name.endsWith("nexus_session") && c.value)).toEqual([]);

  // Same tab, a different account: client-side navigation must not show cached pages.
  await signUp(page);
  await page.getByRole("link", { name: "Documents", exact: true }).first().click();
  await expect(page.getByRole("heading", { level: 1, name: "Documents" })).toBeVisible();
  await expect(page.getByText("Your library is empty")).toBeVisible();
  await expect(page.getByText("handbook.pdf")).toHaveCount(0);
  await page.goBack();
  await page.goBack();
  await expect(page.getByText("handbook.pdf")).toHaveCount(0);
});
