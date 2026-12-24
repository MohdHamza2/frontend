import { expect, test } from "@playwright/test";

// The Connectors page as an admin: an address inside the network is refused, a connector is added without its secret
// ever coming back, a sync runs and reports its failure (the token is made up), and the connector is deleted.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const run = Date.now().toString(36);
const NAME = `e2e-notion-${run}`;
const SECRET = `secret_e2e_${run}`;

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test.afterAll(async ({ request }) => {
  const login = await request.post("/api/v1/auth/login", { form: { username: ADMIN.email, password: ADMIN.password } });
  if (!login.ok()) return;
  const headers = { Authorization: `Bearer ${(await login.json()).access_token}` };
  for (const c of await (await request.get("/api/v1/connectors", { headers })).json())
    if (c.name.endsWith(run)) await request.delete(`/api/v1/connectors/${c.id}`, { headers });
});

test("an admin adds, syncs and deletes a connector", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/connectors");

  await page.getByLabel("Name").fill(`e2e-site-${run}`);
  await page.getByLabel("Start address").fill("http://127.0.0.1:8000/");
  await page.getByRole("button", { name: "Add connector" }).click();
  await expect(page.getByRole("alert")).toBeVisible(); // the server will not read an address on its own network
  await expect(page.getByRole("row").filter({ hasText: `e2e-site-${run}` })).toHaveCount(0);

  await page.getByLabel("Source").selectOption("notion");
  await expect(page.getByText("Copy who can read each file")).toHaveCount(0); // Notion does not report readers
  await page.getByLabel("Name").fill(NAME);
  await page.getByLabel("Integration secret").fill(SECRET);
  await page.getByRole("button", { name: "Add connector" }).click();
  const row = page.getByRole("row").filter({ hasText: NAME });
  await expect(row).toContainText("idle");
  await expect(page.locator("body")).not.toContainText(SECRET);

  await row.getByRole("button", { name: "Sync" }).click();
  await expect(row).toContainText("error", { timeout: 90_000 }); // refused by the service, or unreachable from here
  await expect(row).toContainText("Never synced");

  page.once("dialog", (d) => d.accept());
  await row.getByRole("button", { name: `Delete ${NAME}` }).click();
  await expect(page.getByRole("row").filter({ hasText: NAME })).toHaveCount(0);
});
