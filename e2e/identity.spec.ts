import { expect, test } from "@playwright/test";

// The Identity page as an admin: a provider over plain HTTP is refused, one is added without its secret ever coming
// back and is offered on the sign-in page to a person of this organization, a group is mapped to a role, and a
// provisioning token works until provisioning is switched off. Needs PUBLIC_URL set on the server.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const run = Date.now().toString(36);
const NAME = `e2e-login-${run}`;
const SECRET = `e2e-client-secret-${run}`;
const GROUP = `E2E Editors ${run}`;
let before: { group_roles: object; group_departments: object } | null = null;

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

async function asAdmin(request: import("@playwright/test").APIRequestContext) {
  const login = await request.post("/api/v1/auth/login", { form: { username: ADMIN.email, password: ADMIN.password } });
  return login.ok() ? { Authorization: `Bearer ${(await login.json()).access_token}` } : null;
}

test.afterAll(async ({ request }) => {
  const headers = await asAdmin(request);
  if (!headers) return;
  for (const p of (await (await request.get("/api/v1/admin/identity", { headers })).json()).providers)
    if (p.label.endsWith(run)) await request.delete(`/api/v1/admin/identity/providers/${p.id}`, { headers });
  if (before) await request.put("/api/v1/admin/identity/groups", { headers, data: before });  // the mapping as it was
});

test("an admin sets up a sign-on provider, a group mapping and provisioning", async ({ page, browser, request }) => {
  const headers = await asAdmin(request);
  const start = await (await request.get("/api/v1/admin/identity", { headers: headers! })).json();
  test.skip(!start.public_url, "the server has no PUBLIC_URL");
  before = { group_roles: start.group_roles, group_departments: start.group_departments };

  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).not.toHaveURL(/\/login/);
  await page.goto("/identity");

  await page.getByLabel("Name on the sign-in button").fill(NAME);
  await page.getByLabel("Issuer").fill("http://login.e2e.example.test");
  await page.getByLabel("Client ID").fill("rag");
  await page.getByRole("button", { name: "Add provider" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "https" })).toBeVisible(); // the secret and the keys would travel in the clear
  await expect(page.getByRole("row").filter({ hasText: NAME })).toHaveCount(0);

  await page.getByLabel("Issuer").fill(`https://login.e2e.example.test/${run}`);
  await page.getByLabel("Client secret").fill(SECRET);
  await page.getByLabel("Email domains that may sign in").fill("e2e.example.test");
  await page.getByLabel("Groups claim").fill("groups");
  await page.getByRole("button", { name: "Add provider" }).click();
  const row = page.getByRole("row").filter({ hasText: NAME });
  await expect(row).toContainText("OpenID Connect");
  await expect(row).toContainText("/api/v1/auth/sso/callback");
  await expect(page.locator("body")).not.toContainText(SECRET);
  await expect(page.getByLabel("Client secret")).toHaveValue("");

  // a signed-out person of this organization is offered the provider; the page asks for their address first
  const visitor = await browser.newContext();
  const login = await visitor.newPage();
  await login.goto("/login");
  await login.getByLabel("Email").fill(ADMIN.email);
  await login.getByRole("button", { name: "Use my company login" }).click();
  await expect(login.getByRole("link", { name: NAME })).toHaveAttribute("href", /\/api\/v1\/auth\/sso\/login\?provider=\d+/);
  await login.reload();
  await login.getByLabel("Email").fill(`nobody-${run}@elsewhere.example.test`);
  await login.getByRole("button", { name: "Use my company login" }).click();
  await expect(login.getByRole("alert").filter({ hasText: "No company login" })).toBeVisible();
  await visitor.close();

  await row.getByRole("button", { name: "Switch off" }).click();
  await expect(row).toContainText("off");

  await page.getByRole("button", { name: "Add group" }).click();
  await page.getByLabel("Group name").last().fill(GROUP);
  await page.getByLabel(`Role for ${GROUP}`).selectOption("editor");
  await page.getByRole("button", { name: "Save mapping" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Group mapping saved" })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel(`Role for ${GROUP}`)).toHaveValue("editor");

  if (!start.scim.enabled) {  // an existing token is somebody's working configuration: leave it alone
    await page.getByRole("button", { name: "Create token" }).click();
    const token = (await page.getByTestId("scim-token").textContent()) || "";
    expect(token).toMatch(/^scim_\d+_[\w-]{30,}$/);
    const scim = { Authorization: `Bearer ${token}` };
    expect((await request.get("/api/v1/scim/v2/ServiceProviderConfig", { headers: scim })).status()).toBe(200);
    expect((await request.get("/api/v1/scim/v2/Users?count=1", { headers: scim })).status()).toBe(200);
    page.once("dialog", (d) => d.accept());
    await page.getByRole("button", { name: "Switch off", exact: true }).last().click();
    await expect(page.getByRole("status").filter({ hasText: "Provisioning switched off" })).toBeVisible();
    expect((await request.get("/api/v1/scim/v2/Users?count=1", { headers: scim })).status()).toBe(401);
  }

  page.once("dialog", (d) => d.accept());
  await page.getByRole("row").filter({ hasText: NAME }).getByRole("button", { name: `Delete ${NAME}` }).click();
  await expect(page.getByRole("row").filter({ hasText: NAME })).toHaveCount(0);
});
