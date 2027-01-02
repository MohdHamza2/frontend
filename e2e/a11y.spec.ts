import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { signIn } from "./session";

// Every page, signed in as an admin, checked by axe against WCAG 2.1 A and AA. What a machine can check (names, roles,
// labels, contrast, landmarks) and no more: keyboard order and screen-reader sense still need a person.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const PAGES = ["/", "/knowledge", "/chat", "/research", "/compare", "/search", "/grid", "/watches", "/evals", "/analytics", "/traces", "/knowledge-health", "/settings", "/connectors", "/integrations", "/identity", "/governance", "/admin"];

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

const check = async (page: import("@playwright/test").Page) =>
  (await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze()).violations
    .flatMap((v) => [...new Set(v.nodes.map((n) => `${v.id}: ${n.html.slice(0, 110)}`))].slice(0, 6));

test("the sign-in page has no accessibility violations", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  expect(await check(page)).toEqual([]);
});

test("no page has accessibility violations", async ({ page }) => {
  await signIn(page, ADMIN);
  const found: Record<string, string[]> = {};
  for (const path of PAGES) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle");
    const v = await check(page);
    if (v.length) found[path] = v;
  }
  expect(found).toEqual({});
});
