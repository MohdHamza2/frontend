import { defineConfig } from "@playwright/test";

// Browser tests run against an instance that is already up (local dev, or the compose stack):
//   E2E_BASE_URL=http://localhost:3000 E2E_EMAIL=admin@... E2E_PASSWORD=... npm run e2e
// E2E_CHANNEL=msedge (or chrome) uses an installed browser instead of `npx playwright install chromium`.
export default defineConfig({
  testDir: "e2e",
  workers: 1, // the specs share one organization and build on each other
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: [["list"]],
  use: { baseURL: process.env.E2E_BASE_URL || "http://localhost:3000", channel: process.env.E2E_CHANNEL || undefined, trace: "retain-on-failure" },
});
