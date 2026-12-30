import { expect, Page, test } from "@playwright/test";
import { apiSession, signIn } from "./session";

// End-to-end pass over the workflows a pilot user touches, as an admin and as a viewer.
// Needs an admin account of a running instance (see playwright.config.ts). Everything it creates is removed at the end.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const run = Date.now().toString(36);
const VIEWER = { email: `e2e-viewer-${run}@example.test`, password: `Viewer-${run}-pass` };
const PUBLIC_DOC = `e2e-greenhouse-${run}.txt`;
const PRIVATE_DOC = `e2e-private-${run}.txt`;
const VALVE = `GV-${run}`; // unique per run, so an earlier run's leftovers cannot answer for this one
const FACT = `The greenhouse irrigation valve ${VALVE} is serviced every 45 days by the grounds team.`;

test.describe.configure({ mode: "serial" });
test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test.afterAll(async ({ request }) => {
  // safety net when a test failed before the clean-up test: remove this run's documents and switch off its user
  const headers = await apiSession(request, ADMIN);
  if (!headers) return;
  for (const d of await (await request.get("/api/v1/documents", { headers })).json())
    if ([PUBLIC_DOC, PRIVATE_DOC].includes(d.filename)) await request.delete(`/api/v1/documents/${d.id}`, { headers });
  for (const u of await (await request.get("/api/v1/admin/users", { headers })).json())
    if (u.email === VIEWER.email && u.active) await request.patch(`/api/v1/admin/users/${u.id}`, { headers, data: { active: false } });
});

async function upload(page: Page, name: string, text: string, visibility?: string) {
  await page.goto("/knowledge");
  if (visibility) await page.getByLabel("Who can read it").selectOption(visibility);
  await page.locator('input[type="file"]').setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from(text) });
  const row = page.getByRole("row").filter({ hasText: name });
  await expect(row).toContainText("ready", { timeout: 90_000 });
}

async function ask(page: Page, question: string) {
  await page.goto("/chat");
  await page.getByLabel("Question").fill(question);
  await page.getByLabel("Question").press("Enter");
}

test("sign-in rejects a wrong password and hides sign-up once an organization exists", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByText("Create an organization")).toHaveCount(0);
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill("definitely-not-the-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});

test("a signed-out visitor is sent to the sign-in page", async ({ page }) => {
  await page.goto("/knowledge");
  await expect(page).toHaveURL(/\/login/);
});

test("admin uploads documents and gets a cited answer", async ({ page }) => {
  await signIn(page, ADMIN);
  await upload(page, PUBLIC_DOC, FACT);
  await upload(page, PRIVATE_DOC, "Private memo. The spare key for cabinet Q4 is kept by the night supervisor.", "private");
  await ask(page, `How often is greenhouse irrigation valve ${VALVE} serviced?`);
  await expect(page.getByRole("button", { name: new RegExp(PUBLIC_DOC) }).first()).toBeVisible({ timeout: 90_000 }); // the source it was grounded on
  await expect(page.getByText(/45 days/).first()).toBeVisible({ timeout: 90_000 });
  // Where the entailment model is on (NLI_MODEL; off in CI's stack), every claim is listed with its verdict and its evidence.
  await expect(page.getByText(/Confidence \d+%/).first()).toBeVisible({ timeout: 60_000 });
  const check = page.getByText(/Claim check: \d+ of \d+ claims supported by the sources/);
  if (process.env.E2E_CLAIMS) await expect(check).toBeVisible({ timeout: 30_000 }); // a stack known to run the model must show it
  if (await check.count()) {
    const panel = page.locator("details").filter({ has: check });
    if (!(await panel.getAttribute("open"))) await check.click();
    await expect(panel.getByText("Supported", { exact: true }).first()).toBeVisible();
    await expect(panel.getByText(/\d+% support/).first()).toBeVisible();
    await expect(panel.getByText(/45 days/).first()).toBeVisible(); // the claim, and the passage that decided it
  }
});

test("a question with no evidence is refused instead of answered", async ({ page }) => {
  await signIn(page, ADMIN);
  await ask(page, "What is the boiling point of tungsten in kelvin?");
  await expect(page.getByText(/enough evidence/i).first()).toBeVisible({ timeout: 90_000 });
});

test("search explorer shows the retrieval stages", async ({ page }) => {
  await signIn(page, ADMIN);
  await page.goto("/search");
  await page.getByRole("textbox", { name: "Query" }).fill(`greenhouse irrigation valve ${VALVE}`);
  await page.getByRole("textbox", { name: "Query" }).press("Enter");
  await expect(page.getByRole("main").getByText(PUBLIC_DOC).first()).toBeVisible();
  for (const stage of ["Dense (embeddings)", "Sparse (BM25)", "Fused (RRF)", "Reranked (cross-encoder)"]) await expect(page.getByText(stage).first()).toBeVisible();
});

test("admin creates a viewer", async ({ page }) => {
  await signIn(page, ADMIN);
  await page.goto("/admin");
  await page.getByLabel("Email", { exact: true }).fill(VIEWER.email);
  await page.getByLabel("Name", { exact: true }).fill("E2E Viewer");
  await page.getByLabel("Initial password").fill(VIEWER.password);
  await page.getByRole("button", { name: "Add user" }).click();
  await expect(page.getByRole("row").filter({ hasText: VIEWER.email }).first()).toContainText("viewer");
});

test("a viewer cannot administer, upload, or see a private document", async ({ page }) => {
  await signIn(page, VIEWER);
  await page.goto("/admin");
  await expect(page.getByText("Admins only")).toBeVisible();
  await page.goto("/knowledge");
  await expect(page.getByRole("row").filter({ hasText: PUBLIC_DOC })).toBeVisible();
  await expect(page.getByText(PRIVATE_DOC)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Upload files" })).toHaveCount(0);
  for (const path of ["/admin/users", "/admin/audit", "/admin/org"]) expect((await page.request.get(`/api/v1${path}`)).status()).toBe(403);
  await ask(page, "Who keeps the spare key for cabinet Q4?");
  await expect(page.getByText(/enough evidence/i).first()).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText(/night supervisor/)).toHaveCount(0);
});

test("an admin closes a workspace to everyone off its list", async ({ page }) => {
  const closed = `e2e-closed-${run}`;
  await signIn(page, ADMIN);
  await page.goto("/settings");
  await page.getByLabel("New workspace").fill(closed);
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByRole("button", { name: closed, exact: true }).click();
  await page.getByLabel("Who can open the current workspace").fill(`dept:nobody-${run}`);
  await page.getByRole("button", { name: "Save access" }).click();
  await expect(page.getByRole("row").filter({ hasText: closed })).toContainText(`dept:nobody-${run}`);
  await page.getByText("Sign out").click();
  await expect(page).toHaveURL(/\/login/);
  await signIn(page, VIEWER);
  await expect(page.getByRole("combobox", { name: "Workspace" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Workspace" })).not.toContainText(closed);
  await page.getByText("Sign out").click();
  await expect(page).toHaveURL(/\/login/);
  await signIn(page, ADMIN);
  await page.goto("/settings");
  page.on("dialog", (d) => d.accept());
  await page.getByRole("button", { name: `Delete ${closed}` }).click();
  await expect(page.getByRole("row").filter({ hasText: closed })).toHaveCount(0);
});

test("a request refused for a session that was just replaced does not sign the person out", async ({ page }) => {
  await signIn(page, VIEWER);
  let refused = 0;
  // what a request looks like that left the browser just before a password change gave the person a new session
  await page.route("**/api/v1/documents*", (route) => (refused++ ? route.continue() : route.fulfill({ status: 401, contentType: "application/json", body: '{"detail":"Not authenticated"}' })));
  await page.goto("/knowledge");
  await expect(page.getByRole("row").filter({ hasText: PUBLIC_DOC })).toBeVisible();
  expect(refused).toBeGreaterThan(1);
  await expect(page).toHaveURL(/\/knowledge/);
});

test("a viewer changes their password and the old one stops working", async ({ page }) => {
  await signIn(page, VIEWER);
  await page.goto("/settings");
  const next = `${VIEWER.password}-2`;
  await page.getByLabel("Current password").fill(VIEWER.password);
  await page.getByLabel("New password").fill(next);
  await page.getByRole("button", { name: "Change password" }).click();
  await expect(page.getByText("Password changed")).toBeVisible();
  await page.getByText("Sign out").click();
  await expect(page).toHaveURL(/\/login/);
  await page.getByLabel("Email").fill(VIEWER.email);
  await page.getByLabel("Password").fill(VIEWER.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  VIEWER.password = next;
  await signIn(page, VIEWER);
});

test("admin cleans up: documents deleted, viewer deactivated", async ({ page }) => {
  await signIn(page, ADMIN);
  await page.goto("/knowledge");
  page.on("dialog", (d) => d.accept());
  for (const name of [PUBLIC_DOC, PRIVATE_DOC]) {
    await page.getByRole("row").filter({ hasText: name }).getByTitle("Delete all versions").click();
    await expect(page.getByRole("row").filter({ hasText: name })).toHaveCount(0);
  }
  await page.goto("/admin");
  await page.getByLabel("Find a user by name or email").fill(VIEWER.email);  // the list is paged: an account past the first page is found by name
  await expect(page.getByRole("row").filter({ hasText: "(you)" })).toHaveCount(0);  // the admin's own row is filtered out
  await page.getByRole("row").filter({ hasText: VIEWER.email }).getByTitle("Deactivate").click();
  await expect(page.getByRole("row").filter({ hasText: VIEWER.email }).getByTitle("Reactivate")).toContainText("disabled");
  const res = await page.request.post("/api/v1/auth/login", { form: { username: VIEWER.email, password: VIEWER.password } });
  expect(res.status()).toBe(401);
});
