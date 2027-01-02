import { expect, test } from "@playwright/test";
import { apiSession, signIn } from "./session";

// A grid over two small documents and a standing question, as an admin, from the pages. The two documents are uploaded
// through the API and everything made here is removed again: the grid, the standing question and both documents.
const ADMIN = { email: process.env.E2E_EMAIL || "", password: process.env.E2E_PASSWORD || "" };
const DOCS: [string, string][] = [["e2e_grid_north.md", "North depot\n\nThe north depot opens at 06:15 on weekdays.\n"], ["e2e_grid_south.md", "South depot\n\nThe south depot opens at 07:45 on weekdays.\n"]];

test.skip(!ADMIN.email || !ADMIN.password, "set E2E_EMAIL and E2E_PASSWORD");

test("a grid is filled in from two documents and a standing question gets its first answer", async ({ page, request }) => {
  test.setTimeout(600_000);
  const headers = await apiSession(request, ADMIN);
  expect(headers).not.toBeNull();
  const ids: number[] = [];
  try {
    for (const [name, text] of DOCS) {
      const up = await request.post("/api/v1/documents/upload-doc", { headers: headers!, multipart: { file: { name, mimeType: "text/markdown", buffer: Buffer.from(text) }, visibility: "org" } });
      expect(up.ok()).toBeTruthy();
      const { document_id, task_id } = await up.json();
      ids.push(document_id);
      await expect.poll(async () => (await (await request.get(`/api/v1/documents/task/${task_id}`, { headers: headers! })).json()).status, { timeout: 180_000 }).toBe("SUCCESS");
    }
    await signIn(page, ADMIN);

    await page.goto("/grid");
    await page.getByLabel("Filter documents by name").fill("e2e_grid_");
    for (const [name] of DOCS) await page.getByLabel(name, { exact: true }).check();
    await page.getByLabel(/^Questions, one per line/).fill("When does the depot open?");
    await page.getByRole("button", { name: "Fill in 2 cells" }).click();
    const table = page.getByRole("table");
    await expect(table.getByText("06:15")).toBeVisible({ timeout: 420_000 });
    await expect(table.getByText("07:45")).toBeVisible({ timeout: 420_000 });
    await expect(page.getByRole("link", { name: "Download as CSV" })).toBeVisible();
    const csv = await request.get(await page.getByRole("link", { name: "Download as CSV" }).getAttribute("href") as string, { headers: headers! });
    expect(await csv.text()).toContain("e2e_grid_north.md");
    await page.getByRole("button", { name: /^Delete grid / }).first().click();
    await expect(page.getByRole("table")).toHaveCount(0);

    await page.goto("/watches");
    await page.getByLabel("Question").fill("When does the north depot open?");
    await page.getByRole("button", { name: "Add" }).click();
    await expect(page.getByText(/^Checked /)).toBeVisible({ timeout: 240_000 });
    await expect(page.getByText("06:15").first()).toBeVisible();
    await page.getByRole("button", { name: "Delete the standing question: When does the north depot open?" }).click();
    await expect(page.getByText("No standing question yet")).toBeVisible();
  } finally {
    for (const id of ids) await request.delete(`/api/v1/documents/${id}`, { headers: headers! });
  }
});
