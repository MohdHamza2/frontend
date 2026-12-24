import { APIRequestContext, Page } from "@playwright/test";

// Sign-in allows ten a minute per account, and the admin signs in in every spec. A refusal for that reason, and only
// that one, is waited out here; anything else that goes wrong at sign-in still fails the test.
type Who = { email: string; password: string };

export async function signIn(page: Page, who: Who) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(who.email);
  await page.getByLabel("Password").fill(who.password);
  for (let i = 0; ; i++) {
    await page.getByRole("button", { name: "Sign in" }).click();
    const limited = page.getByRole("alert").filter({ hasText: "Rate limit" });
    const signedIn = await Promise.race([
      page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 20_000 }).then(() => true),
      limited.waitFor({ timeout: 20_000 }).then(() => false),
    ]);
    if (signedIn) return;
    if (i === 6) throw new Error("sign-in is still rate limited after waiting");
    await page.waitForTimeout(12_000);
  }
}

/** The Authorization header of an API session, or null when sign-in is refused for another reason than the limit. */
export async function apiSession(request: APIRequestContext, who: Who) {
  for (let i = 0; ; i++) {
    const login = await request.post("/api/v1/auth/login", { form: { username: who.email, password: who.password } });
    if (login.ok()) return { Authorization: `Bearer ${(await login.json()).access_token}` };
    if (login.status() !== 429 || i === 6) return null;
    await new Promise((r) => setTimeout(r, 12_000));
  }
}
