import { expect, test } from "@playwright/test";
import { signIn } from "./session";

// The pages that report on the knowledge base itself, as an admin: governance shows what the sensitive-data scan found,
// a knowledge health check runs to the end and shows its counts, the evaluation page offers tuning, and chat has the
// date field for answers "as of" a day. Nothing is created that needs removing: a health report is kept by design.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test("governance, knowledge health, tuning and the as-of date are there for an admin", async ({ page }) => {
  test.setTimeout(480_000);
  await signIn(page, ADMIN);

  await page.goto("/governance");
  await expect(page.getByRole("heading", { name: "Sensitive data found" })).toBeVisible();
  await expect(page.getByRole("heading", { name: /^Exposure/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: "What can one person open" })).toBeVisible();

  await page.goto("/knowledge-health");
  await page.getByRole("button", { name: "Run a check now" }).click();
  await expect(page.getByText(/^Checked /)).toBeVisible({ timeout: 360_000 }); // a large workspace uses the report's whole time budget (300 s)
  for (const tile of ["Questions with no answer", "Possible disagreements", "Documents past a date they state", "Answers whose source changed"])
    await expect(page.getByRole("status").getByText(tile, { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Documents that may disagree" })).toBeVisible();

  await page.goto("/evals");
  await expect(page.getByRole("heading", { name: "Tune retrieval" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Find better settings" })).toBeDisabled();  // no dataset chosen

  await page.goto("/chat");
  await expect(page.getByLabel(/^As of date/)).toBeVisible();
});
