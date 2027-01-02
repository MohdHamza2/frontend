import { expect, test } from "@playwright/test";
import { signIn } from "./session";

// What a keyboard and a screen reader need beyond what axe can see: a way past the menu, every control reachable with Tab
// and showing where focus is, a title per page, and an announcement when an answer arrives. Driven by a script, so it
// holds the mechanics; whether the order and the wording make sense still needs a person with a screen reader.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const PAGES = ["/", "/knowledge", "/chat", "/research", "/compare", "/search", "/grid", "/watches", "/evals", "/analytics", "/traces", "/knowledge-health", "/settings", "/connectors", "/integrations", "/identity", "/governance", "/admin"];

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test("the first Tab stop skips the menu, and each page has its own title", async ({ page }) => {
  await signIn(page, ADMIN);
  const titles: string[] = [];
  for (const path of PAGES) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page).toHaveTitle(/ · LexiScan$/);
    titles.push(await page.title());
  }
  expect(new Set(titles).size).toBe(PAGES.length);
  const skip = page.getByRole("link", { name: "Skip to content" });
  await page.keyboard.press("Tab");
  // the development server adds its own toolbar button in front of the page; a built app has none
  if (await page.evaluate(() => document.activeElement?.tagName === "NEXTJS-PORTAL")) await page.keyboard.press("Tab");
  await expect(skip).toBeFocused();
  await expect(skip).toBeInViewport();
  await page.keyboard.press("Enter");
  expect(await page.evaluate(() => document.activeElement?.id)).toBe("main");
});

test("every control on every page is reached with Tab and shows where focus is", async ({ page }) => {
  await signIn(page, ADMIN);
  const found: Record<string, string[]> = {};
  for (const path of PAGES) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("networkidle");
    const want = await page.evaluate(() => {
      const shown = (e: Element) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== "hidden";
      const all = [...document.querySelectorAll('a[href], button:not([disabled]), input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])')].filter(shown);
      all.forEach((e, i) => e.setAttribute("data-kb", String(i)));
      // radio buttons of one group share a Tab stop (arrow keys move inside the group)
      const groups = new Set<string>();
      return all.filter((e) => !(e instanceof HTMLInputElement && e.type === "radio" && e.name && (groups.has(e.name) || !groups.add(e.name)))).length;
    });
    const seen = new Set<string>(), unclear: string[] = [];
    for (let i = 0; i < want + 8 && seen.size < want; i++) {
      await page.keyboard.press("Tab");
      const at = await page.evaluate(() => {
        const e = document.activeElement as HTMLElement | null;
        if (!e || e === document.body) return null;
        const cs = getComputedStyle(e), box = e.closest("label") ? getComputedStyle(e.closest("label")!) : null;
        const ring = (s: CSSStyleDeclaration) => (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) > 0) || s.boxShadow !== "none";
        const r = e.getBoundingClientRect();
        return { id: e.getAttribute("data-kb"), html: e.outerHTML.slice(0, 110), ring: (r.width > 4 && ring(cs)) || (!!box && ring(box)) };
      });
      if (!at?.id) continue;  // the browser's own chrome, or an element that appeared after the count
      seen.add(at.id);
      if (!at.ring) unclear.push(`no focus indicator: ${at.html}`);
    }
    const missed = await page.evaluate((ids) => [...document.querySelectorAll("[data-kb]")]
      .filter((e) => !ids.includes(e.getAttribute("data-kb")!) && !(e instanceof HTMLInputElement && e.type === "radio"))
      .map((e) => `not reached: ${e.outerHTML.slice(0, 110)}`), [...seen]);
    const v = [...new Set([...missed, ...unclear])].slice(0, 8);
    if (v.length) found[path] = v;
  }
  expect(found).toEqual({});
});

test("a question asked from the keyboard is answered and the answer is announced", async ({ page }) => {
  await signIn(page, ADMIN);
  await page.goto("/chat");
  await page.getByPlaceholder(/ask/i).first().focus();
  await page.keyboard.type("What is this workspace about?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status").filter({ hasText: "Answer ready" })).toHaveCount(1, { timeout: 120_000 });
});
