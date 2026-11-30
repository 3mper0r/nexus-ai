import { expect, type Page, test } from "@playwright/test";

/**
 * Streaming answers through the complete chain Caddy → Next.js → API (M6 audit).
 * Runs only against the scripted-model variant of the deployed stack
 * (deploy/testing/scripted-models.yaml, DEPLOY_SCRIPTED=1): the production images, the
 * scripted demo models of the CI browser job, no API key and no paid calls.
 */

test.skip(process.env.DEPLOY_SCRIPTED !== "1", "needs the scripted-model deployment");

const USER = process.env.DEPLOY_USER_A ?? "accept-a@example.com";
const PASSWORD = process.env.DEPLOY_PASSWORD ?? "";

async function signIn(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Email").fill(USER);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Overview" })).toBeVisible();
}

test("RAG and agent answers stream incrementally through Caddy, render under the CSP, keep model HTML inert", async ({
  page,
}) => {
  const violations: string[] = [];
  page.on("console", (m) => {
    if (/Content Security Policy|Refused to/i.test(m.text())) violations.push(m.text());
  });
  const dialogs: string[] = [];
  page.on("dialog", async (d) => {
    dialogs.push(d.message());
    await d.dismiss();
  });
  const sse: { status: number; type: string; encoding: string }[] = [];
  page.on("response", (r) => {
    if (/\/api\/conversations\/[0-9a-f-]{36}\/messages$/.test(r.url())) {
      const h = r.headers();
      sse.push({ status: r.status(), type: h["content-type"] ?? "", encoding: h["content-encoding"] ?? "" });
    }
  });

  await signIn(page);
  await page.goto("/chat");
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}/);
  const log = page.getByRole("log", { name: "Conversation" });

  // Record how the conversation's text grows while the answer streams.
  await log.evaluate((el) => {
    const w = window as unknown as { __growth: { t: number; n: number }[] };
    w.__growth = [];
    new MutationObserver(() => w.__growth.push({ t: performance.now(), n: el.textContent?.length ?? 0 })).observe(el, {
      subtree: true,
      childList: true,
      characterData: true,
    });
  });
  await page.getByLabel("Your question").fill("How long are customer records kept?");
  await page.getByRole("button", { name: "Ask" }).click();
  await expect(log).toContainText("A second passage supports the deletion rule", { timeout: 30_000 });
  const growth = await page.evaluate(() => (window as unknown as { __growth: { t: number; n: number }[] }).__growth);
  const lengths = [...new Set(growth.map((g) => g.n))];
  const first = growth.at(0);
  const last = growth.at(-1);
  const span = first && last ? last.t - first.t : 0;
  // The scripted answer has about 40 words, 30 ms apart: a buffered response would
  // arrive in one or two steps.
  expect(lengths.length, "distinct text lengths while streaming").toBeGreaterThan(10);
  expect(span, "ms between first and last visible update").toBeGreaterThan(500);

  await expect(log.getByRole("link", { name: /\[?1\]?|Source 1/ }).first()).toBeVisible();
  await expect(log).toContainText("<script>alert('x')</script>"); // shown as text
  expect(await log.locator("script").count()).toBe(0);

  await page.getByText("Agent", { exact: true }).click();
  await page.getByLabel("Your question").fill("Compare retention and deletion.");
  await page.getByRole("button", { name: "Research" }).click();
  // The agent's final answer (after its tool calls), with a Markdown table and citations.
  await expect(log).toContainText("A second passage adds a detail", { timeout: 30_000 });
  await expect(log.locator("table").first()).toBeVisible();

  expect(sse.length).toBeGreaterThanOrEqual(2);
  for (const r of sse) {
    expect(r.status).toBe(200);
    expect(r.type).toContain("text/event-stream");
  }
  expect(dialogs, "no script from model output ran").toEqual([]);
  expect(violations).toEqual([]);
});
