import { expect, test } from "@playwright/test";
import { signIn } from "./session";

// The Webhooks card on Integrations as an admin: an address without https is refused, one is added and its secret shown
// once, a test delivery is queued and listed, and the endpoint is removed. The address ends in .invalid, which never
// resolves, so nothing leaves the machine: the delivery is expected to fail, and the page has to say so.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
let removed = false;
const URL = `https://hooks-${Date.now().toString(36)}.invalid/rag`;

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test.afterAll(() => {
  if (!removed) console.warn(`the test did not get to removing ${URL}: remove it on the Integrations page`);
});

test("an admin adds a webhook, sends a test and removes it", async ({ page }) => {
  await signIn(page, ADMIN);
  await page.goto("/integrations");

  await page.getByLabel("Address").fill(URL.replace("https://", "http://"));
  await page.getByRole("button", { name: "Add webhook" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "starts with https://" })).toBeVisible();

  await page.getByLabel("Address").fill(URL);
  await page.getByRole("button", { name: "Add webhook" }).click();
  await expect(page.getByTestId("webhook-secret")).toHaveText(/^whsec_/);
  const row = page.getByRole("row").filter({ hasText: URL });
  await expect(row).toBeVisible();

  await row.getByRole("button", { name: "Send test" }).click();
  const sent = page.getByRole("row").filter({ hasText: "ping" });
  await expect(sent).toBeVisible();
  // the loop tries it within seconds; an address that does not resolve is a failed attempt that waits for its next try
  await expect(async () => {
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(sent).toContainText(/pending|failed/);
    await expect(sent.getByRole("cell").nth(3)).toHaveText("1");
  }).toPass({ timeout: 40_000 });

  page.once("dialog", (d) => d.accept());
  await row.getByRole("button", { name: `Remove webhook ${URL}` }).click();
  await expect(row).toHaveCount(0);
  removed = true;
  await page.reload();
  await expect(page.getByTestId("webhook-secret")).toHaveCount(0);  // shown once
});
